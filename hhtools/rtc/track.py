"""Backpressure-aware aiortc video and a small, strictly typed playback protocol."""

from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace

from aiortc import RTCDataChannel, VideoStreamTrack
from aiortc.mediastreams import VIDEO_CLOCK_RATE, VIDEO_TIME_BASE, MediaStreamError
from av import VideoFrame
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .scene import Renderer, Scene, View


class Control(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    paused: bool | None = None
    frame: int | None = Field(None, ge=0)
    azimuth: float | None = Field(None, ge=-360, le=360)
    elevation: float | None = Field(None, ge=-85, le=85)
    zoom: float | None = Field(None, ge=0.25, le=4)


class ReplayTrack(VideoStreamTrack):
    def __init__(self) -> None:
        super().__init__()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rtc-render")
        self._renderer: Renderer | None = None
        self.channel: RTCDataChannel | None = None
        self.view = View()
        self.paused = False
        self._position = 0.0
        self._last: float | None = None
        self._origin: float | None = None
        self._next_frame = 0.0
        self._next_status = 0.0
        self.last_contact = time.monotonic()
        self._window = self.last_contact
        self._messages = 0

    def _open(self, scene: Scene) -> None:
        self._renderer = Renderer(scene)
        self._renderer.render(self.view)  # Surface GL errors before sending an SDP answer.
        self.fps = self._renderer.fps
        self.frames = len(self._renderer.poses)

    async def open(self, scene: Scene) -> None:
        await asyncio.get_running_loop().run_in_executor(self.pool, self._open, scene)

    def _release(self) -> None:
        if self._renderer is not None:
            self._renderer.close()
            self._renderer = None

    async def release(self) -> None:
        self.stop()
        try:
            # Serialized after any render/initialization still executing on cancellation.
            await asyncio.get_running_loop().run_in_executor(self.pool, self._release)
        finally:
            self.pool.shutdown(wait=False)

    def control(self, data: object) -> None:
        now = time.monotonic()
        if now - self._window >= 1:
            self._messages = 0
            self._window = now
        self._messages += 1
        if self._messages > 90 or not isinstance(data, str) or len(data) > 512:
            return
        if data == "ping":
            self.last_contact = now
            return
        try:
            command = Control.model_validate_json(data)
        except ValidationError:
            return
        if command.frame is not None and command.frame >= self.frames:
            return
        self.last_contact = now
        if command.paused is not None:
            self.paused = command.paused
        if command.frame is not None or command.paused is not None:
            self._position = float(self.view.frame if command.frame is None else command.frame)
            self._last = None
        self.view = replace(self.view, **command.model_dump(exclude={"paused"}, exclude_none=True))

    def _render(self, view: View) -> VideoFrame:
        assert self._renderer is not None
        return VideoFrame.from_ndarray(self._renderer.render(view), format="rgb24")

    async def recv(self) -> VideoFrame:
        # Pull one frame at a time. Slow encoders skip poses instead of accumulating work.
        interval = 1 / (10 if self.paused else 30)
        await asyncio.sleep(max(0, self._next_frame - time.monotonic()))
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        self._next_frame = now + interval
        if self._origin is None:
            self._origin = now
        if not self.paused and self._last is not None:
            self._position = (self._position + (now - self._last) * self.fps) % self.frames
        self._last = now
        view = self.view = replace(self.view, frame=int(self._position))
        frame = await asyncio.get_running_loop().run_in_executor(self.pool, self._render, view)
        frame.pts = round((now - self._origin) * VIDEO_CLOCK_RATE)
        frame.time_base = VIDEO_TIME_BASE
        channel = self.channel
        if (
            now >= self._next_status
            and view == self.view
            and channel is not None
            and channel.readyState == "open"
            and channel.bufferedAmount < 16_384
        ):
            self._next_status = now + 0.1
            channel.send(
                json.dumps(
                    {
                        **asdict(view),
                        "frames": self.frames,
                        "fps": self.fps,
                        "paused": self.paused,
                    }
                )
            )
        return frame
