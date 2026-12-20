"""Authenticated, non-trickle WebRTC signaling for project-scoped replays."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, Literal
from uuid import uuid4

from aiortc import (
    RTCConfiguration,
    RTCDataChannel,
    RTCIceServer,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.sdp import SessionDescription
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from .application import Application, ApplicationTrack
from .scene import Scene
from .track import ReplayTrack


class Offer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["offer"]
    sdp: str = Field(min_length=1, max_length=65_536)
    scene: str = Field(min_length=1, max_length=128)


def _valid_offer(sdp: str) -> bool:
    # Never accept client media, extra transceivers, or an unbounded candidate list.
    try:
        media = SessionDescription.parse(sdp).media
        return (
            sorted(m.kind for m in media) == ["application", "video"]
            and all(m.port or getattr(m, "bundle_only", False) for m in media)
            and all(m.direction == "recvonly" for m in media if m.kind == "video")
            and sum(len(m.ice_candidates) for m in media) <= 64
        )
    except Exception:
        return False


class _Session:
    def __init__(
        self,
        owner: str,
        expires_at: int,
        ice: list[RTCIceServer],
        sessions: dict[str, _Session],
        idle_timeout: float,
        app_port: int | None = None,
    ):
        self.id = uuid4().hex
        self.owner = owner
        self.sessions = sessions
        self.pc = RTCPeerConnection(RTCConfiguration(iceServers=ice))
        self.app_port = app_port
        self.track = ApplicationTrack() if app_port else ReplayTrack()
        self._idle_timeout = idle_timeout
        self._deadline = time.monotonic() + min(3600, expires_at - time.time())
        self._timer: asyncio.TimerHandle | None = None
        self._closing: asyncio.Task[None] | None = None
        self.pc.on("connectionstatechange", self._state_changed)
        self.pc.on("datachannel", self._channel)
        self.track.on("ended", self.close)

    def _state_changed(self) -> None:
        if self.pc.connectionState in {"failed", "closed", "disconnected"}:
            self.close()

    def _channel(self, channel: RTCDataChannel) -> None:
        if channel.label != "control" or self.track.channel is not None:
            channel.close()
            return
        self.track.channel = channel
        channel.on("message", self.track.control)
        channel.on("close", self.close)

    def _check_deadline(self) -> None:
        remaining = min(self._deadline, self.track.last_contact + self._idle_timeout)
        delay = remaining - time.monotonic()
        if delay <= 0:
            self.close()
        else:
            self._timer = asyncio.get_running_loop().call_later(delay, self._check_deadline)

    async def answer(self, scene: Scene | Application, offer: Offer) -> dict[str, str]:
        try:
            await self.pc.setRemoteDescription(RTCSessionDescription(offer.sdp, offer.type))
        except Exception as exc:
            raise HTTPException(400, "Invalid WebRTC offer") from exc
        try:
            if isinstance(self.track, ApplicationTrack) and isinstance(scene, Application):
                await self.track.open(scene)
            elif isinstance(self.track, ReplayTrack) and isinstance(scene, Scene):
                await self.track.open(scene)
            else:
                raise ValueError("incompatible stream")
        except Exception as exc:
            raise HTTPException(
                503, "Application unavailable" if self.app_port else "MuJoCo replay unavailable"
            ) from exc
        self.pc.addTrack(self.track)
        await self.pc.setLocalDescription(await self.pc.createAnswer())
        local = self.pc.localDescription
        if self._closing is not None or local is None:
            raise HTTPException(503, "WebRTC session closed")
        if time.monotonic() >= self._deadline:
            raise HTTPException(401, "Credential expired")
        self.track.last_contact = time.monotonic()
        self._check_deadline()
        return {"id": self.id, "type": local.type, "sdp": local.sdp}

    def close(self) -> asyncio.Task[None]:
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        return self._closing

    async def _close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        try:
            await self.pc.close()
        finally:
            try:
                await self.track.release()
            finally:
                self.sessions.pop(self.id, None)


def create_rtc_router(
    *,
    scenes: Mapping[str, Scene],
    authorize: Callable[..., Any],
    resolve_scene: Callable[[str, str], Scene | None] | None = None,
    ice_servers: Sequence[dict[str, Any]] = (),
    applications: Mapping[str, Application] | None = None,
    max_sessions: int = 2,
    idle_timeout: float = 45,
) -> APIRouter:
    """Authorize with 'project:subject' or ('project:subject', expiry in Unix seconds)."""
    if max_sessions < 1 or not 0 < idle_timeout <= 3600:
        raise ValueError("Invalid WebRTC limits")
    catalog = dict(scenes)
    instances = dict(applications or {})
    if any(key.startswith("app-") for key in catalog):
        raise ValueError("app- is reserved")
    ice = [RTCIceServer(**entry) for entry in ice_servers]
    sessions: dict[str, _Session] = {}
    resolving = 0

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await asyncio.gather(*(s.close() for s in list(sessions.values())))

    router = APIRouter(lifespan=lifespan)

    async def principal(response: Response, user: Any = Depends(authorize)) -> tuple[str, int]:
        expires_at = int(time.time()) + 3601
        if isinstance(user, tuple) and len(user) == 2:
            user, expires_at = user
            if not isinstance(expires_at, int) or expires_at <= time.time():
                raise HTTPException(401, "Credential expired")
        if (
            not isinstance(user, str)
            or user.count(":") != 1
            or not all(part.strip() for part in user.split(":"))
        ):
            raise HTTPException(403, "A project and subject are required")
        response.headers["Cache-Control"] = "no-store"
        return user, expires_at

    def allowed(owner: str, scene: Scene) -> bool:
        return not scene.projects or owner.partition(":")[0] in scene.projects

    @router.get("/config")
    async def config(identity: tuple[str, int] = Depends(principal)) -> dict[str, Any]:
        owner, _ = identity
        return {
            "scenes": [key for key, value in catalog.items() if allowed(owner, value)],
            "iceServers": list(ice_servers),
            **(
                {
                    "applications": [
                        k for k, v in instances.items() if v.project == owner.partition(":")[0]
                    ]
                }
                if instances
                else {}
            ),
        }

    @router.post("/offer")
    async def negotiate(
        offer: Offer, identity: tuple[str, int] = Depends(principal)
    ) -> dict[str, str]:
        nonlocal resolving
        owner, expires_at = identity
        if len(sessions) + resolving >= max_sessions:
            raise HTTPException(429, "WebRTC viewer limit reached")
        scene: Scene | Application | None
        instance = None
        if offer.scene.startswith("app-"):
            instance = instances.get(offer.scene[4:])
            if instance is None or instance.project != owner.partition(":")[0]:
                raise HTTPException(404, "Unknown instance")
            if any(s.app_port == instance.port for s in sessions.values()):
                raise HTTPException(409, "Application is in use")
            scene = instance
        else:
            scene = catalog.get(offer.scene)
        if scene is None and resolve_scene is not None:
            # Reserve capacity before taking a potentially large job snapshot.
            resolving += 1
            try:
                scene = await run_in_threadpool(resolve_scene, owner, offer.scene)
            finally:
                resolving -= 1
        if scene is None or (isinstance(scene, Scene) and not allowed(owner, scene)):
            raise HTTPException(404, "Unknown scene")
        if not _valid_offer(offer.sdp):
            raise HTTPException(400, "Expected a receive-only video offer with a data channel")
        # Atomically transfer the lookup slot to the session on this event loop.
        session = _Session(
            owner, expires_at, ice, sessions, idle_timeout, instance.port if instance else None
        )
        sessions[session.id] = session
        try:
            async with asyncio.timeout(20):
                return await session.answer(scene, offer)
        except BaseException as exc:
            await asyncio.shield(session.close())
            if isinstance(exc, (HTTPException, asyncio.CancelledError)):
                raise
            if isinstance(exc, TimeoutError):
                raise HTTPException(504, "WebRTC setup timed out") from exc
            if isinstance(exc, Exception):
                raise HTTPException(400, "WebRTC negotiation failed") from exc
            raise

    @router.delete("/sessions/{session_id}", status_code=204)
    async def disconnect(
        session_id: str, identity: tuple[str, int] = Depends(principal)
    ) -> Response:
        owner, _ = identity
        session = sessions.get(session_id)
        if session is None or session.owner != owner:
            raise HTTPException(404, "Unknown session")
        await asyncio.shield(session.close())
        return Response(status_code=204)

    return router
