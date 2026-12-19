"""Opt-in end-to-end test against an installed upstream model and a local G1 URDF."""

import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest


@pytest.mark.skipif(not os.environ.get("HHTOOLS_TEST_G1_URDF"), reason="opt-in GMR smoke test")
def test_real_gmr_plugin_replay_ws_and_reset(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from hhtools.cli.teleop import _load_robot_arg
    from hhtools.io.bvh import load_bvh
    from hhtools.plugins import run_offline
    from hhtools.retarget.teleop import build_motion_slot_map, extract_motion_teleop_frame
    from hhtools.web.server.routes.teleop import register_teleop_routes

    model = _load_robot_arg(os.environ["HHTOOLS_TEST_G1_URDF"])
    path = Path(__file__).parents[2] / "assets/motions/mimic/LAFAN/dance1_subject2.bvh"
    motion = load_bvh(path)
    motion.positions = motion.positions[:8]
    motion.quaternions = motion.quaternions[:8]
    result = run_offline("gmr", motion, model, skeleton="lafan1")
    assert result.joint_q.shape == (8, 36)
    assert np.isfinite(result.joint_q).all()
    assert not np.allclose(result.joint_q[0], result.joint_q[-1])

    app = FastAPI()
    monkeypatch.setenv("HHTOOLS_ALLOWED_SOLVER_PLUGINS", "gmr")
    register_teleop_routes(app, state=SimpleNamespace(robots={model.preset.name: model}))
    client = TestClient(app)
    config = {
        "type": "configure",
        "robot": model.preset.name,
        "mode": "full",
        "hands": "off",
        "backend": "gmr",
        "skeleton": "lafan1",
        "nominal_fps": motion.framerate,
    }
    slots = build_motion_slot_map(motion)
    with client.websocket_connect("/ws/teleop", headers={"Host": "127.0.0.1"}) as ws:
        ws.send_json(config)
        reply = ws.receive_json()
        assert reply["type"] == "configured", reply
        for _ in range(2):
            for idx in range(8):
                frame = extract_motion_teleop_frame(motion, idx, slots)
                ws.send_json(
                    {
                        "type": "frame",
                        "seq": idx,
                        "dt": frame.dt,
                        "poses": {k: [p.tolist(), q.tolist()] for k, (p, q) in frame.poses.items()},
                    }
                )
                response = ws.receive_json()
                assert response["type"] == "pose", response
                np.testing.assert_allclose(response["joint_q"], result.joint_q[idx], atol=1e-6)
            ws.send_json({"type": "reset"})
            assert ws.receive_json()["type"] == "reset_ok"


@pytest.mark.skipif(not os.environ.get("HHTOOLS_TEST_G1_URDF"), reason="opt-in GMR smoke test")
def test_gmr_installed_cli_and_stream_export_same_trajectory(tmp_path):
    """Exercise the two real CLI commands with the documented plugin and NPZ fields."""
    import json

    from typer.testing import CliRunner

    from hhtools.cli.plugins import app as plugin_cli
    from hhtools.cli.teleop import app as teleop_cli
    from hhtools.io.bvh import load_bvh
    from hhtools.io.npz import save_npz

    path = Path(__file__).parents[2] / "assets/motions/mimic/LAFAN/dance1_subject2.bvh"
    clip = load_bvh(path)
    clip.positions = clip.positions[:8]
    clip.quaternions = clip.quaternions[:8]
    source = tmp_path / "human.npz"
    save_npz(clip, source)
    runner = CliRunner()
    rows = json.loads(runner.invoke(plugin_cli, ["list", "--json"]).stdout)
    info = next(row for row in rows if row["id"] == "gmr")
    assert info["available"] and info["stream"] and info["offline"]
    args = [
        str(source),
        "--robot",
        os.environ["HHTOOLS_TEST_G1_URDF"],
        "--backend",
        "gmr",
        "--skeleton",
        "lafan1",
    ]
    offline = tmp_path / "clip.npz"
    stream = tmp_path / "stream.npz"
    executed = runner.invoke(plugin_cli, ["run", *args, "--output", str(offline)])
    assert executed.exit_code == 0, (executed.output, executed.exception)
    replay = runner.invoke(
        teleop_cli, ["replay", *args, "--mode", "full", "--hands", "off", "--output", str(stream)]
    )
    assert replay.exit_code == 0, (replay.output, replay.exception)
    with np.load(offline, allow_pickle=False) as a, np.load(stream, allow_pickle=False) as b:
        assert a["retarget_backend"] == b["retarget_backend"] == "gmr"
        assert a["root_quat_format"] == b["root_quat_format"] == "xyzw"
        assert a["joint_q"].shape == (8, 36)
        np.testing.assert_array_equal(a["dof_names"], b["dof_names"])
        np.testing.assert_array_equal(a["joint_q"], b["joint_q"])
