"""Stream one operator-assigned HHTools WebUI. No host desktop or shell access."""

from __future__ import annotations

import asyncio
import io
import json
import re
import time
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
from typing import Any, Literal

from aiortc import RTCDataChannel, VideoStreamTrack
from aiortc.mediastreams import VIDEO_CLOCK_RATE, VIDEO_TIME_BASE, MediaStreamError
from av import VideoFrame
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError

WIDTH, HEIGHT = 1280, 720


@dataclass(frozen=True)
class Application:
    project: str
    port: int
    channel: Literal["chrome", "chromium"] = "chromium"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    type: Literal["move", "down", "up", "wheel", "keyDown", "keyUp", "reset", "text"]
    x: float = Field(0, ge=0, le=1)
    y: float = Field(0, ge=0, le=1)
    button: Literal["left", "middle", "right"] = "left"
    dx: float = Field(0, ge=-2048, le=2048)
    dy: float = Field(0, ge=-2048, le=2048)
    key: str = Field("", max_length=20)
    text: str = Field("", max_length=96)


_KEY = re.compile(
    r"(?:Arrow(?:Left|Right|Up|Down)|Tab|Enter|Escape|Backspace|Delete|Home|End|"
    r"PageDown|PageUp|Shift|Control|Alt|Meta|[ -~])"
)


class ApplicationTrack(VideoStreamTrack):
    """A fresh, ephemeral browser per connection, one bounded ordered input stream."""

    def __init__(self) -> None:
        super().__init__()
        self.channel: RTCDataChannel | None = None
        self.last_contact = time.monotonic()
        self._stack = AsyncExitStack()
        self._page: Any = None
        self._inputs: asyncio.Queue[Input] = asyncio.Queue(maxsize=128)
        self._last_move: Input | None = None
        self._pump: asyncio.Task[None] | None = None
        self._buttons: set[str] = set()
        self._keys: set[str] = set()
        self._next = self._start = self._status = 0.0

    async def open(self, instance: Application) -> None:
        from playwright.async_api import async_playwright

        pw = await self._stack.enter_async_context(async_playwright())
        browser = await pw.chromium.launch(
            channel=instance.channel, chromium_sandbox=True, headless=True
        )
        self._stack.push_async_callback(browser.close)
        context = await browser.new_context(
            viewport={"width": WIDTH, "height": HEIGHT},
            accept_downloads=False,
            service_workers="block",
            permissions=[],
        )
        self._stack.push_async_callback(context.close)
        origin = instance.origin + "/"
        ws = origin.replace("http://", "ws://", 1)

        async def restrict(route: Any) -> None:
            # fetch(max_redirects=0) also keeps redirects inside the allowlist.
            req = route.request
            if not req.url.startswith(origin) or (
                req.is_navigation_request() and req.url != origin
            ):
                await route.abort()
            else:
                # Never let Chromium follow a redirect to a different service.
                response = await route.fetch(max_redirects=0)
                try:
                    if 300 <= response.status < 400:
                        await route.abort()
                    else:
                        await route.fulfill(response=response)
                finally:
                    await response.dispose()

        async def socket(route: Any) -> None:
            if route.url.startswith(ws):
                route.connect_to_server()
            else:
                await route.close()

        await context.route("**/*", restrict)
        await context.route_web_socket("**/*", socket)
        page = self._page = await context.new_page()
        page.on("popup", lambda popup: asyncio.create_task(popup.close()))
        page.on("close", lambda *_: self.stop())
        page.on("crash", lambda *_: self.stop())
        health = await context.request.get(origin + "api/health", max_redirects=0, timeout=3500)
        if health.status != 200 or not (await health.json()).get("ui_build"):
            raise ValueError("not a ready HHTools WebUI")
        await page.goto(origin, wait_until="domcontentloaded", timeout=8000)
        await page.locator("#app-root > *").first.wait_for(state="visible", timeout=4000)
        self._pump = asyncio.create_task(self._dispatch())
        self._start = time.monotonic()

    def control(self, data: object) -> None:
        if data == "ping":
            self.last_contact = time.monotonic()
            return
        if not isinstance(data, str) or len(data) > 512:
            return
        try:
            event = Input.model_validate_json(data)
        except ValidationError:
            return
        if event.type.startswith("key") and not _KEY.fullmatch(event.key):
            return
        self.last_contact = time.monotonic()
        # Only coalesce consecutive moves still waiting in the FIFO.
        if event.type == "move" and self._last_move is not None:
            self._last_move.x, self._last_move.y = event.x, event.y
            return
        self._last_move = event if event.type == "move" else None
        if self._inputs.full():
            # Fail closed instead of losing button-up / key-up.
            self.stop()
        else:
            self._inputs.put_nowait(event)

    async def _dispatch(self) -> None:
        try:
            while True:
                e = await self._inputs.get()
                if self._last_move is e:
                    self._last_move = None
                mouse, keyboard = self._page.mouse, self._page.keyboard
                if e.type == "reset":
                    while self._buttons:
                        await mouse.up(button=self._buttons.pop())
                    while self._keys:
                        await keyboard.up(self._keys.pop())
                elif e.type == "text":
                    await keyboard.insert_text(e.text)
                elif e.type == "keyDown":
                    self._keys.add(e.key)
                    await keyboard.down(e.key)
                elif e.type == "keyUp":
                    self._keys.discard(e.key)
                    await keyboard.up(e.key)
                else:
                    await mouse.move(e.x * (WIDTH - 1), e.y * (HEIGHT - 1))
                    if e.type == "down":
                        self._buttons.add(e.button)
                        await mouse.down(button=e.button)
                    elif e.type == "up":
                        self._buttons.discard(e.button)
                        await mouse.up(button=e.button)
                    elif e.type == "wheel":
                        await mouse.wheel(e.dx, e.dy)
        except Exception:
            self.stop()

    async def recv(self) -> VideoFrame:
        await asyncio.sleep(max(0, self._next - time.monotonic()))
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        self._next = now + 1 / 24
        try:
            # Pull only when the encoder is ready. No queue of stale screen frames.
            jpeg = await self._page.screenshot(type="jpeg", quality=86, timeout=5000)
            frame = await asyncio.to_thread(self._decode, jpeg)
        except Exception as exc:
            self.stop()
            raise MediaStreamError from exc
        frame.pts = round((now - self._start) * VIDEO_CLOCK_RATE)
        frame.time_base = VIDEO_TIME_BASE
        if now >= self._status and self.channel and self.channel.readyState == "open":
            self.channel.send(json.dumps({"ready": True, "width": WIDTH, "height": HEIGHT}))
            self._status = now + 2
        return frame

    @staticmethod
    def _decode(data: bytes) -> VideoFrame:
        with Image.open(io.BytesIO(data)) as image:
            return VideoFrame.from_image(image)

    async def release(self) -> None:
        self.stop()
        if self._pump is not None:
            self._pump.cancel()
            with suppress(asyncio.CancelledError):
                await self._pump
        await self._stack.aclose()
