"""Real aiortc peers. No external STUN service, microphone, webcam or robot is needed."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from itertools import product
from pathlib import Path

import numpy as np
import pytest

aiortc = pytest.importorskip("aiortc")
httpx = pytest.importorskip("httpx")
mj = pytest.importorskip("mujoco")
fastapi = pytest.importorskip("fastapi")

from hhtools.rtc import Scene, create_rtc_router  # noqa: E402
from hhtools.rtc.scene import Renderer, View, load_trajectory  # noqa: E402
from hhtools.rtc.track import ReplayTrack  # noqa: E402

uses_gl = pytest.mark.skipif(
    sys.platform.startswith("linux")
    and not os.getenv("DISPLAY")
    and os.getenv("MUJOCO_GL") not in {"egl", "osmesa"},
    reason="Set MUJOCO_GL=osmesa or egl on headless Linux",
)

XML = """
<mujoco>
  <worldbody>
    <body><freejoint/><geom type="box" size=".1 .1 .25"/>
      <body><joint name="lift" type="slide"/>
        <joint name="turn" type="hinge"/>
        <geom type="box" size=".3 .08 .05" pos=".3 0 .12" rgba=".1 .6 1 1"/>
      </body>
    </body>
  </worldbody>
</mujoco>
"""


def _write_scene(tmp_path: Path, **kwargs) -> Scene:
    xml = tmp_path / "example.xml"
    xml.write_text(XML)
    path = tmp_path / "example.npz"
    data = {
        "joint_q": [[1, 2, 3, 0, 0, 0, 1, 0.1, 0.2], [2, 3, 4, 0, 0, 1, 0, 1.2, 0.3]],
        "dof_names": ["turn", "lift"],
        "root_quat_format": "xyzw",
        "sample_rate": 2.0,
    }
    np.savez(path, **(data | kwargs))
    return Scene(xml, path, ("alpha",))


def test_named_joints_and_rotation(tmp_path):
    model = mj.MjModel.from_xml_string(XML)
    scene = _write_scene(tmp_path)
    poses, fps = load_trajectory(model, scene.trajectory.read_bytes())
    assert fps == 2.0
    np.testing.assert_allclose(poses[0], [1, 2, 3, 1, 0, 0, 0, 0.2, 0.1])
    np.testing.assert_allclose(poses[1], [2, 3, 4, 0, 0, 0, 1, 0.3, 1.2])


@pytest.mark.parametrize(
    "overrides",
    [
        {"joint_q": [[0] * 9]},
        {"joint_q": [[np.nan] * 9]},
        {"joint_q": [[1] * 8]},
        {"dof_names": ["turn", "turn"]},
        {"dof_names": ["turn", "missing"]},
        {"dof_names": np.array(["turn", "lift"], dtype=object)},
        {"root_quat_format": "invalid"},
        {"sample_rate": 0},
        {"fps": 30},
    ],
)
def test_bad_replay_rejected(tmp_path, overrides):
    scene = _write_scene(tmp_path, **overrides)
    with pytest.raises(ValueError):
        load_trajectory(mj.MjModel.from_xml_string(XML), scene.trajectory)


def test_controls_are_strict():
    track = ReplayTrack()
    track.frames = 2
    for invalid in (
        b"binary",
        "bad",
        '{"zoom":NaN}',
        '{"frame":2}',
        '{"paused":1}',
        '{"elevation":86}',
        '{"frame":1,"path":"bad"}',
        '{"zoom":2}' + " " * 512,
    ):
        track.control(invalid)
    assert track.view == View()
    assert not track.paused
    track.control('{"frame":1,"paused":true,"zoom":2}')
    assert track.view == View(frame=1, zoom=2)
    assert track.paused
    asyncio.run(track.release())


def _app(scenes: dict[str, Scene], idle_timeout=45, resolve_scene=None):
    def auth(user: str = fastapi.Header("")) -> str | tuple[str, int]:
        if not user:
            raise fastapi.HTTPException(401)
        if user == "expired":
            return "alpha:sam", 1
        return user

    app = fastapi.FastAPI()
    app.include_router(
        create_rtc_router(
            scenes=scenes,
            authorize=auth,
            resolve_scene=resolve_scene,
            max_sessions=1,
            idle_timeout=idle_timeout,
        )
    )
    return app


def test_access_and_invalid_offers(tmp_path):
    from fastapi.testclient import TestClient

    def resolve(owner, scene_id):
        assert owner == "beta:sam"
        assert scene_id != "private"
        return Scene(projects=("alpha",)) if scene_id == "job-88" else None

    app = _app({"public": Scene(), "private": _write_scene(tmp_path)}, resolve_scene=resolve)
    with TestClient(app) as c:
        assert c.get("/config").status_code == 401
        c.headers["user"] = "expired"
        assert c.get("/config").status_code == 401
        c.headers["user"] = "bad"
        assert c.get("/config").status_code == 403
        c.headers["user"] = "beta:sam"
        config = c.get("/config")
        assert config.headers["cache-control"] == "no-store"
        assert config.json() == {"scenes": ["public"], "iceServers": []}
        offer = {"scene": "private", "sdp": "bad", "type": "offer"}
        assert c.post("/offer", json=offer).status_code == 404
        assert c.post("/offer", json=offer | {"scene": "../example"}).status_code == 404
        assert c.post("/offer", json=offer | {"scene": "job-88"}).status_code == 404
        c.headers["user"] = "alpha:sam"
        assert c.post("/offer", json=offer).status_code == 400
        assert c.post("/offer", json=offer | {"path": "x"}).status_code == 422


@uses_gl
@pytest.mark.parametrize("close_channel", [True, False])
def test_loopback_video_seek_and_close(tmp_path, close_channel):
    configured = _write_scene(tmp_path)
    scene = Scene(configured.xml, configured.trajectory.read_bytes(), configured.projects)
    asyncio.run(_loopback(scene, close_channel))


async def _loopback(scene, close_channel):
    def resolve(owner, scene_id):
        return scene if owner == "alpha:sam" and scene_id == "job-73" else None

    app = _app({}, resolve_scene=resolve)
    pc = aiortc.RTCPeerConnection(aiortc.RTCConfiguration(iceServers=[]))
    video = asyncio.Queue()
    pc.on("track", video.put_nowait)
    pc.addTransceiver("video", direction="recvonly")
    channel = pc.createDataChannel("control")
    messages = asyncio.Queue()
    channel.on("message", lambda msg: messages.put_nowait(json.loads(msg)))

    async def seek(frame, zoom):
        channel.send(json.dumps({"frame": frame, "paused": True, "zoom": zoom}))
        while True:
            status = await messages.get()
            if status["frame"] == frame and status["paused"]:
                assert status["zoom"] == zoom
                assert status["frames"] == 2
                assert status["fps"] == 2
                return

    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as c,
        asyncio.timeout(15),
    ):
        try:
            c.headers["user"] = "alpha:sam"
            await pc.setLocalDescription(await pc.createOffer())
            offer = {"scene": "job-73", "sdp": pc.localDescription.sdp, "type": "offer"}
            res = await c.post("/offer", json=offer)
            assert res.status_code == 200, res.text
            assert (await c.post("/offer", json=offer)).status_code == 429
            answer = res.json()
            path = "/sessions/" + answer["id"]
            await pc.setRemoteDescription(
                aiortc.RTCSessionDescription(
                    sdp=answer["sdp"],
                    type=answer["type"],
                )
            )
            track = await video.get()
            first = await track.recv()
            assert (first.width, first.height) == (640, 360)
            assert first.to_ndarray(format="rgb24").std() > 5
            await messages.get()
            await seek(1, 1.5)
            # Flush the decoder's pre-seek video and inspect rendered pixels.
            for _ in range(4):
                magnified = await track.recv()
            await seek(0, 1.0)
            for _ in range(4):
                normal = await track.recv()
            assert normal.pts > magnified.pts
            a = magnified.to_ndarray(format="rgb24")
            b = normal.to_ndarray(format="rgb24")
            assert np.abs(a.astype(float) - b).mean() > 1
            c.headers["user"] = "alpha:someone-else"
            assert (await c.delete(path)).status_code == 404
            c.headers["user"] = "alpha:sam"
            if close_channel:
                channel.close()
                # Repeated malformed offers cannot allocate new renderers.
                while True:
                    result = await c.post("/offer", json=offer | {"sdp": "invalid"})
                    if result.status_code != 429:
                        assert result.status_code == 400
                        break
                    await asyncio.sleep(0.02)
            else:
                assert (await c.delete(path)).status_code == 204
            assert (await c.delete(path)).status_code == 404
        finally:
            await pc.close()


@uses_gl
def test_unanswered_session_expires(tmp_path):
    async def exercise():
        broken = Scene(tmp_path / "private-model.xml", tmp_path / "missing.npz")
        app = _app({"demo": Scene(), "broken": broken}, idle_timeout=0.2)
        pc = aiortc.RTCPeerConnection(aiortc.RTCConfiguration(iceServers=[]))
        pc.addTransceiver("video", direction="recvonly")
        pc.createDataChannel("control")
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url="http://test") as c,
        ):
            try:
                c.headers["user"] = "alpha:sam"
                await pc.setLocalDescription(await pc.createOffer())
                offer = {"scene": "demo", "sdp": pc.localDescription.sdp, "type": "offer"}
                unavailable = await c.post("/offer", json=offer | {"scene": "broken"})
                assert unavailable.status_code == 503
                assert "private-model" not in unavailable.text
                assert (await c.post("/offer", json=offer)).status_code == 200
                assert (await c.post("/offer", json=offer)).status_code == 429
                await asyncio.sleep(0.6)
                assert (await c.post("/offer", json=offer)).status_code == 200
            finally:
                await pc.close()

    asyncio.run(exercise())


def test_snapshot_reserves_capacity_before_file_read():
    started = threading.Event()
    ready = threading.Event()

    def resolve(_owner, _name):
        started.set()
        assert ready.wait(timeout=4)

    async def exercise():
        app = _app({}, resolve_scene=resolve)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            c.headers["user"] = "alpha:sam"
            offer = {"scene": "job-1", "sdp": "unused", "type": "offer"}
            first = asyncio.create_task(c.post("/offer", json=offer))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                assert (await c.post("/offer", json=offer)).status_code == 429
            finally:
                ready.set()
            assert (await first).status_code == 404
            assert (await c.post("/offer", json=offer)).status_code == 404

    asyncio.run(exercise())


@uses_gl
def test_reference_grid_is_visual_only(tmp_path):
    renderer = Renderer(_write_scene(tmp_path))
    try:
        source = mj.MjModel.from_xml_string(XML)
        for view in (View(), View(frame=1, azimuth=45, elevation=-32)):
            renderer.render(view)
            np.testing.assert_allclose(renderer.data.qpos, renderer.poses[view.frame])
            assert renderer.model.ngeom == source.ngeom
            assert renderer.model.nlight == source.nlight
            assert renderer.renderer.scene.ngeom > source.ngeom
            assert renderer.renderer.scene.nlight > 1
            # The complete robot fits above and below the optical axis.
            eye = renderer.renderer.scene.camera[0]
            extents = source.geom_aabb[:, 3:]
            corners = np.array(list(product((-1, 1), repeat=3)))
            for i in range(source.ngeom):
                local = source.geom_aabb[i, :3] + corners * extents[i]
                world = (
                    local @ renderer.data.geom_xmat[i].reshape(3, 3).T + renderer.data.geom_xpos[i]
                )
                depth = (world - eye.pos) @ eye.forward
                height = np.abs((world - eye.pos) @ eye.up)
                assert (height < depth * eye.frustum_top / eye.frustum_near).all()
    finally:
        renderer.close()


def test_application_registered_for_one_project():
    from fastapi.testclient import TestClient

    from hhtools.rtc.application import Application

    def auth(user: str = fastapi.Header()) -> str:
        return user

    app = fastapi.FastAPI()
    app.include_router(
        create_rtc_router(
            scenes={}, authorize=auth, applications={"Lab": Application("alpha", 8101)}
        )
    )
    offer = {"type": "offer", "sdp": "invalid", "scene": "app-Lab"}
    with TestClient(app) as client:
        client.headers["user"] = "beta:test"
        assert client.get("/config").json()["applications"] == []
        assert client.post("/offer", json=offer).status_code == 404
        client.headers["user"] = "alpha:test"
        assert client.get("/config").json()["applications"] == ["Lab"]
        assert client.post("/offer", json=offer).status_code == 400
        assert client.post("/offer", json=offer | {"scene": "app-Foo"}).status_code == 404
    with pytest.raises(ValueError, match="reserved"):
        create_rtc_router(scenes={"app-Lab": Scene()}, authorize=auth)


def test_application_input_limits():
    from hhtools.rtc.application import ApplicationTrack

    async def exercise():
        track = ApplicationTrack()
        for data in (
            '{"type":"down","x":-2}',
            '{"type":"move","y":2}',
            '{"type":"keyDown","key":"F12"}',
            '{"type":"text","text":"bad","command":"no"}',
            b"bad",
            "ping",
        ):
            track.control(data)
        assert track._inputs.empty()
        for kind in ("down", "move", "up", "reset"):
            track.control(json.dumps({"type": kind, "x": 0.5, "y": 0.1}))
            assert track._inputs.get_nowait().type == kind
        track.control('{"type":"down"}')
        for i in range(1001):
            track.control(json.dumps({"type": "move", "x": i / 1000}))
        track.control('{"type":"up"}')
        assert track._inputs.get_nowait().type == "down"
        assert track._inputs.get_nowait().x == 1
        assert track._inputs.get_nowait().type == "up"
        assert track.readyState == "live"
        for _ in range(129):
            track.control('{"type":"reset"}')
        assert track.readyState == "ended"
        await track.release()

    asyncio.run(exercise())
