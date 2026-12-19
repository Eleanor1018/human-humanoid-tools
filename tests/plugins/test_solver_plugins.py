"""SDK contract tests. No heavy solver or downloaded robot is needed."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from hhtools.plugins import (
    BodyStep,
    PluginError,
    SolverPlugin,
    get_plugin,
    list_plugins,
    run_offline,
)
from hhtools.retarget.plugins import registry
from hhtools.retarget.retarget_result import RetargetedMotion
from hhtools.retarget.teleop import TeleopConfig, TeleopEngine, TeleopFrame


class Session:
    closed = False

    def __init__(self, ctx):
        self.reset()

    def step(self, poses, dt, *, mode, human_height_m):
        self.count += 1
        return BodyStep([0, 0, 0, 0, 0, 0, 1, self.count])

    def warmup(self, modes, warmup_steps):
        self.reset()

    def reset(self):
        self.count = 0

    def calibrate(self, poses, *, human_height_m):
        return {"height": human_height_m}

    def close(self):
        self.closed = True


def clip(motion, robot, *, skeleton, options):
    poses = np.zeros((motion.num_frames, 8), np.float32)
    poses[:, 6] = 1
    return RetargetedMotion("demo", poses, motion.framerate, robot.dof_names())


ROBOT = SimpleNamespace(preset=SimpleNamespace(name="toy"), dof_names=lambda: ("knee",))
DEMO = SolverPlugin("demo", "Example", "1.0", 1, Session, clip, ("full",), ("toy",), ("xyz",))
CONFIG = TeleopConfig(backend="demo", skeleton="xyz", hands_mode="off", mode="full")


@pytest.fixture
def installed(monkeypatch):
    loaded = []

    def entry(name, plugin):
        def load():
            loaded.append(name)
            if plugin is None:
                raise ImportError("test")
            return plugin

        return SimpleNamespace(name=name, load=load)

    entries = [
        entry("frax", None),
        entry("demo", DEMO),
        entry("crash", None),
        entry("bad", replace(DEMO, id="bad", api_version=2)),
        entry("missing", replace(DEMO, id="missing", dependencies=("no_such_hhtools_module",))),
        entry("collision", None),
        entry("collision", None),
    ]
    monkeypatch.setattr(registry.metadata, "entry_points", lambda **kw: entries)
    monkeypatch.delenv("HHTOOLS_ALLOWED_SOLVER_PLUGINS", raising=False)
    return loaded


def test_discovery_and_remote_approval_precede_load(installed, monkeypatch):
    assert [row["id"] for row in list_plugins(remote=True)] == ["frax"]
    assert not installed
    with pytest.raises(PluginError, match="administrator"):
        get_plugin("demo", remote=True)
    with pytest.raises(PluginError, match="invalid solver ID"):
        get_plugin("../module:factory")
    assert not installed
    monkeypatch.setenv("HHTOOLS_ALLOWED_SOLVER_PLUGINS", "demo, *")
    assert [row["id"] for row in list_plugins(remote=True)] == ["frax", "demo"]
    assert installed == ["demo"]
    providers = {row["id"]: row for row in list_plugins()}
    assert "duplicate" in providers["collision"]["reason"]
    assert "plugin API" in providers["bad"]["reason"]
    assert "dependencies" in providers["missing"]["reason"]
    assert "ImportError" in providers["crash"]["reason"]
    assert providers["demo"]["available"]
    assert "frax" not in installed
    with pytest.raises(PluginError, match="unknown"):
        get_plugin("absent")


def test_session_reset_close_and_no_qp_claim(installed):
    frame = TeleopFrame(poses={}, mode="full")
    with TeleopEngine(ROBOT, CONFIG) as first, TeleopEngine(ROBOT, CONFIG) as second:
        with pytest.raises(PluginError, match="unwarmed"):
            first.step(frame, allow_lazy_compile=False)
        assert first.warmup("all")["warmed_modes"] == ["full"]
        assert first.step(frame).joint_q[-1] == 1
        assert first.step(frame).joint_q[-1] == 2
        result = second.step(frame)
        assert result.joint_q[-1] == 1
        assert result.to_wire_dict()["diagnostics"]["qp_converged"] is None
        first.reset()
        assert first.step(frame).joint_q[-1] == 1
        assert second.calibrate(replace(frame, human_height_m=1.8)) == {"height": 1.8}
    assert first.locomotion.solver.closed and second.locomotion.solver.closed
    with pytest.raises(RuntimeError, match="closed"):
        first.step(frame)


@pytest.mark.parametrize("pose", [[0] * 8, [0] * 7, [0, 0, 0, 0, 0, 0, 1, float("nan")]])
def test_bad_pose_fails_before_wire(installed, monkeypatch, pose):
    monkeypatch.setattr(Session, "step", lambda *a, **kw: BodyStep(pose))
    with TeleopEngine(ROBOT, CONFIG) as engine, pytest.raises(PluginError):
        engine.step(TeleopFrame())


def test_wrong_mode_skeleton_or_robot(installed):
    for config in (replace(CONFIG, mode="four_point"), replace(CONFIG, skeleton="other")):
        with pytest.raises(PluginError):
            TeleopEngine(ROBOT, config)
    with pytest.raises(PluginError, match="robot"):
        TeleopEngine(SimpleNamespace(preset=SimpleNamespace(name="other")), CONFIG)


def test_offline_contract(installed, monkeypatch):
    motion = SimpleNamespace(num_frames=2, framerate=30.0)
    result = run_offline("demo", motion, ROBOT, skeleton="xyz")
    assert result.joint_q.shape == (2, 8)
    assert result.meta == {"retarget_backend": "demo", "plugin_version": "1.0"}
    for corrupted in (
        replace(result, joint_q=result.joint_q[:1]),
        replace(result, sample_rate=60.0),
        replace(result, dof_names=("hip",)),
    ):

        def invalid(*args, out=corrupted, **kwargs):
            return out

        monkeypatch.setattr(
            "hhtools.retarget.plugins.runtime.get_plugin",
            lambda *a, f=invalid, **k: replace(DEMO, offline=f),
        )
        with pytest.raises(PluginError):
            run_offline("demo", motion, ROBOT, skeleton="xyz")


def test_plugin_websocket_lifecycle(installed, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hhtools.web.server.routes.teleop import register_teleop_routes

    app = FastAPI()
    register_teleop_routes(app, state=SimpleNamespace(robots={"toy": ROBOT}))
    client = TestClient(app)
    cfg = {
        "type": "configure",
        "robot": "toy",
        "mode": "full",
        "hands": "off",
        "backend": "demo",
        "skeleton": "xyz",
    }
    assert client.post("/api/teleop/warmup", json=cfg).status_code == 400
    with client.websocket_connect("/ws/teleop", headers={"Host": "127.0.0.1"}) as ws:
        ws.send_json(cfg)
        assert ws.receive_json()["code"] == "CONFIGURE_FAILED"
    assert not installed
    monkeypatch.setenv("HHTOOLS_ALLOWED_SOLVER_PLUGINS", "demo")
    assert client.post("/api/teleop/warmup", json=cfg).json()["backend"] == "demo"
    ids = [p["id"] for p in client.get("/api/teleop/capabilities").json()["backends"]]
    assert ids == ["frax", "demo"]
    for _ in range(2):
        with client.websocket_connect("/ws/teleop", headers={"Host": "127.0.0.1"}) as ws:
            ws.send_json(cfg)
            assert ws.receive_json()["backend"] == "demo"
            for count in [1, 2]:
                ws.send_json({"type": "frame", "poses": {}})
                assert ws.receive_json()["joint_q"][-1] == count
            ws.send_json({"type": "reset"})
            assert ws.receive_json()["type"] == "reset_ok"
            ws.send_json({"type": "frame", "poses": {}})
            assert ws.receive_json()["joint_q"][-1] == 1


def test_cli_plugin_export_and_input_guard(tmp_path, installed, monkeypatch):
    from typer.testing import CliRunner

    from hhtools.cli import plugins, retarget, teleop

    src = tmp_path / "source.npz"
    src.write_bytes(b"preserved")
    dest = tmp_path / "result.npz"
    monkeypatch.setattr(teleop, "_load_robot_arg", lambda x: ROBOT)
    monkeypatch.setattr(
        retarget, "_load_motion_any", lambda x: SimpleNamespace(num_frames=2, framerate=30.0)
    )
    cli = CliRunner()
    args = ["run", str(src), "--backend", "demo", "--robot", "toy", "--skeleton", "xyz", "--output"]
    assert cli.invoke(plugins.app, [*args, str(src)]).exit_code != 0
    assert src.read_bytes() == b"preserved"
    result = cli.invoke(plugins.app, [*args, str(dest)])
    assert result.exit_code == 0, (result.output, result.exception)
    with np.load(dest, allow_pickle=False) as loaded:
        assert loaded["joint_q"].shape == (2, 8)
        assert str(loaded["retarget_backend"]) == "demo"
    rows = json.loads(cli.invoke(plugins.app, ["list", "--json"]).stdout)
    assert "demo" in [r["id"] for r in rows]


def test_gmr_mapping_and_qpos_addresses(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "examples/plugins/gmr"))
    import hhtools_gmr as gmr

    poses = {
        name: SimpleNamespace(
            pos=np.array([0.0, 0.0, i]), weight_scale=1.0, quat_xyzw=np.array([1.0, 0.0, i, 3.0])
        )
        for i, name in enumerate(sorted(gmr._REQUIRED))
    }
    frame = gmr._frame(poses)
    foot, rot = frame["LeftFootMod"]
    np.testing.assert_array_equal(foot, poses["left_ankle"].pos)
    np.testing.assert_array_equal(rot, poses["left_foot"].quat_xyzw[[3, 0, 1, 2]])
    with pytest.raises(PluginError, match="trackers"):
        gmr._frame({})
    model = SimpleNamespace(
        nq=36, njnt=30, jnt_qposadr=[0, *range(7, 36)], joint=lambda i: SimpleNamespace(name=str(i))
    )
    names = [str(i) for i in range(29, 0, -1)]
    order = gmr._indices(model, names)
    assert order.tolist() == [0, 1, 2, 4, 5, 6, 3, *range(35, 6, -1)]
    with pytest.raises(PluginError):
        gmr._indices(model, ["wrong"] * 29)


def test_plugin_exit_and_unadvertised_hands(installed, monkeypatch):
    def exits(*args, **kwargs):
        raise SystemExit(1)

    monkeypatch.setattr(Session, "step", exits)
    with TeleopEngine(ROBOT, CONFIG) as engine, pytest.raises(PluginError, match="SystemExit"):
        engine.step(TeleopFrame())
    with pytest.raises(PluginError, match="hands"):
        TeleopEngine(ROBOT, replace(CONFIG, hands_mode="on"))


def test_calibration_metadata_cannot_spoof_protocol(installed, monkeypatch):
    monkeypatch.setattr(Session, "calibrate", lambda *a, **k: {"type": "configured"})
    with TeleopEngine(ROBOT, CONFIG) as engine, pytest.raises(PluginError, match="calibration"):
        engine.calibrate(TeleopFrame())


def test_stream_result_is_a_snapshot_when_plugin_reuses_scratch(installed, monkeypatch):
    scratch = np.zeros(8, dtype=np.float32)
    scratch[6] = 1.0

    def reuse(*args, **kwargs):
        scratch[7] += 1
        return BodyStep(scratch, max_slack=np.float32(0.5))

    monkeypatch.setattr(Session, "step", reuse)
    with TeleopEngine(ROBOT, CONFIG) as engine:
        previous = engine.step(TeleopFrame())
        latest = engine.step(TeleopFrame())
        assert previous.joint_q[7] == 1
        assert latest.joint_q[7] == 2
        assert not np.shares_memory(previous.joint_q, scratch)
        assert json.loads(json.dumps(latest.to_wire_dict()))["diagnostics"]["max_slack"] == 0.5


def test_urdf_alias_is_explicit_and_checks_both_entry_points(installed, monkeypatch):
    robot = SimpleNamespace(
        preset=SimpleNamespace(name="drop_folder__toy", urdf_path=Path("/models/toy.urdf")),
        dof_names=ROBOT.dof_names,
    )
    with pytest.raises(PluginError, match="robot"):
        TeleopEngine(robot, CONFIG)
    provider = replace(DEMO, urdf_stems=("toy",))
    monkeypatch.setattr("hhtools.retarget.plugins.runtime.get_plugin", lambda *a, **k: provider)
    with TeleopEngine(robot, CONFIG) as engine:
        assert engine.step(TeleopFrame()).joint_q[-1] == 1
    source = SimpleNamespace(num_frames=2, framerate=30.0)
    assert run_offline("demo", source, robot, skeleton="xyz").num_frames == 2
    robot.preset.urdf_path = Path("/models/wrong.urdf")
    with pytest.raises(PluginError, match="robot"):
        run_offline("demo", source, robot, skeleton="xyz")


@pytest.mark.parametrize("objects", [False, True])
@pytest.mark.parametrize("terrain", [False, True])
def test_scene_capabilities_are_independent_and_preserve_source(monkeypatch, objects, terrain):
    source = SimpleNamespace(num_frames=2, framerate=30, objects=[object()], terrain=object())
    seen = []
    provider = replace(
        DEMO,
        validate_motion=seen.append,
        supports_objects=objects,
        supports_terrain=terrain,
    )
    monkeypatch.setattr(registry, "_load", lambda *a: provider)
    if objects and terrain:
        run_offline("demo", source, ROBOT, skeleton="xyz")
        assert seen == [source]
    else:
        with pytest.raises(PluginError, match="scene objects|terrain"):
            run_offline("demo", source, ROBOT, skeleton="xyz")
        assert not seen
