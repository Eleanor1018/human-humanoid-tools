"""CPU-only RP1 conversion and invocation tests. PartyMimic is never imported."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from hhtools.remote import partymimic as pm
from hhtools.remote.tasks import TaskContext, resolve_task

_NAMES = [f"joint_{n}" for n in range(28)]


def _xml(path: Path, names: list[str]) -> None:
    joints = "".join(f'<joint type="hinge" name="{name}"/>' for name in names)
    path.write_text(
        "<mujoco><default><joint/></default><worldbody><body><freejoint/>"
        + joints
        + "</body></worldbody></mujoco>"
    )


def _raw(path: Path, **updates):
    labels = _NAMES[::-1] + [f"finger_{j}" for j in range(22)]
    q = np.zeros((16, len(labels) + 7))
    q[:, :3] = [1, 2, 3]
    q[:, 3:7] = [0.6, 0, 0, 0.8]
    q[:, 7:] = np.arange(len(labels))
    fields = dict(joint_q=q, dof_names=labels, sample_rate=30.0, root_quat_format="xyzw")
    np.savez(path, **(fields | updates))


@pytest.fixture
def cpu(tmp_path):
    source = tmp_path / "raw.npz"
    _raw(source)
    mjcf = tmp_path / "rp1.xml"
    _xml(mjcf, _NAMES)
    return TaskContext(source, tmp_path / "converted", {}, {"mjcf": str(mjcf)}, "cpu:0")


@pytest.fixture
def gpu(cpu, tmp_path):
    pm._prepare_files(cpu.asset, Path(cpu.settings["mjcf"]), cpu.output)
    # Deliberately not a serialized model. Invocation construction cannot deserialize it.
    ckpt = tmp_path / "last.pt"
    ckpt.write_bytes(b"opaque trusted checkpoint")
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    work = tmp_path / "PartyMimic"
    (work / "src").mkdir(parents=True)
    return TaskContext(
        cpu.output / "motions",
        tmp_path / "run",
        {},
        {"python": str(python), "workdir": str(work), "checkpoints": {"baseline": str(ckpt)}},
        "gpu:2",
    )


def test_prepare_cpu_module_end_to_end(cpu):
    invocation = resolve_task("prepare")(cpu)
    assert invocation.outputs == ("manifest.json", "input.npz")
    subprocess.run(invocation.argv, env=os.environ | invocation.environment, check=True, timeout=20)
    converted = cpu.output / "input.npz"
    manifest = json.loads((cpu.output / "manifest.json").read_text())
    assert manifest["dof_names"] == _NAMES
    info = manifest["clips"][0]
    assert info["frames"] == 16 and info["extra_dofs"] == 22
    assert info["sha256"] == hashlib.sha256(converted.read_bytes()).hexdigest()
    with np.load(converted, allow_pickle=False) as data:
        assert data["fps"].item() == 30
        assert data["body_pos_w"].shape == (16, 1, 3)
        assert data["body_quat_w"].shape == (16, 1, 4)
        np.testing.assert_allclose(data["body_pos_w"][0, 0], [1, 2, 3])
        np.testing.assert_allclose(data["body_quat_w"][0, 0], [0.8, 0.6, 0, 0])
        np.testing.assert_array_equal(data["joint_pos"], np.tile(np.arange(27, -1, -1), (16, 1)))


def test_prepare_batch_preserves_clips_and_fails_closed(cpu, tmp_path):
    root = tmp_path / "input"
    root.mkdir()
    _raw(root / "A.npz", fps=[30])
    _raw(root / "B.npz", root_quat_format="wxyz")
    assert pm.prepare(replace(cpu, asset=root)).outputs == ("manifest.json",)
    with pytest.raises(ValueError):
        pm._prepare_files(root, Path(cpu.settings["mjcf"]), cpu.output)
    assert not (cpu.output / "motions").exists()
    _raw(root / "B.npz", sample_rate=60)
    pm._prepare_files(root, Path(cpu.settings["mjcf"]), cpu.output)
    report = json.loads((cpu.output / "manifest.json").read_text())
    assert [item["fps"] for item in report["clips"]] == [30, 60]
    assert len(list((cpu.output / "motions").glob("*.npz"))) == 2
    with pytest.raises(FileExistsError):
        pm._prepare_files(root, Path(cpu.settings["mjcf"]), cpu.output)


@pytest.mark.parametrize(
    "change",
    [
        {"root_quat_format": "wxyz"},
        {"dof_names": ["joint_0"] * 50},
        {"dof_names": _NAMES[:-1]},
        {"dof_names": np.array(_NAMES, dtype=object)},
        {"root_coord_count": 6},
        {"fps": 50},
        {"sample_rate": 0},
        {"sample_rate": np.inf},
        {"joint_q": np.zeros((16, 57))},
        {"joint_q": np.full((16, 57), np.nan)},
        {"joint_q": np.zeros((16, 56))},
        {"sample_rate": 1000},
    ],
)
def test_bad_input_and_pickle_are_rejected(cpu, change):
    _raw(cpu.asset, **change)
    with pytest.raises(ValueError):
        pm._prepare_files(cpu.asset, Path(cpu.settings["mjcf"]), cpu.output)
    assert not (cpu.output / "manifest.json").exists()


def test_invalid_model_and_unexpected_sources(cpu, tmp_path):
    path = Path(cpu.settings["mjcf"])
    _xml(path, _NAMES[:-1])
    with pytest.raises(ValueError):
        pm._prepare_files(cpu.asset, path, cpu.output)
    link = tmp_path / "linked.npz"
    link.symlink_to(cpu.asset)
    for ctx in (
        replace(cpu, asset=link),
        replace(cpu, resource="gpu:0"),
        replace(cpu, options={"mjcf": "/private/model.xml"}),
    ):
        with pytest.raises(ValueError):
            pm.prepare(ctx)


def test_train_command_and_progress(gpu):
    plan = resolve_task("train")(replace(gpu, options={"iterations": 100, "init": "baseline"}))
    argv = plan.argv
    assert argv[0] == gpu.settings["python"] and "partymimic.train" in argv
    assert argv[argv.index("--robot") + 1] == "rp1"
    assert argv[argv.index("--init") + 1] == gpu.settings["checkpoints"]["baseline"]
    assert argv[argv.index("--motion_dir") + 1] == str(gpu.asset)
    assert "--resume" not in argv and "--pipeline" not in argv
    assert plan.environment["PM_HOOK"] == "" and "CUDA_VISIBLE_DEVICES" not in plan.environment
    assert plan.observe() == (0.0, {})
    gpu.output.mkdir()
    csv = gpu.output / "train_log.csv"
    csv.write_text("iteration,wm_loss,pi_loss,ep_ret_norm\n25,0.3,nan,0.5\n50,0.1,")
    assert plan.observe() == (0.25, {"iteration": 25, "wm_loss": 0.3, "ep_ret_norm": 0.5})
    with csv.open("a") as out:
        out.write("1.2,0.8\n")
    assert plan.observe()[0] == 0.5


def test_resume_header_and_metrics(gpu):
    plan = pm.train(replace(gpu, options={"resume": "baseline", "iterations": 100}))
    assert "--resume" in plan.argv and "--init" not in plan.argv
    csv = gpu.output / "train_log.csv"
    assert "wm_skip" in csv.read_text()
    row = ["75"] + ["1.2"] * csv.read_text().count(",")
    with csv.open("a") as out:
        out.write(",".join(row) + "\n")
    progress, metrics = plan.observe()
    assert progress == 0.75 and len(metrics) == 12 and metrics["v_skip"] == 1.2
    assert {"train_log.csv", "last.pt"}.issubset(plan.outputs)


def test_evaluation_command(gpu):
    plan = resolve_task("evaluate")(
        replace(gpu, options={"checkpoint": "baseline", "record": True})
    )
    argv = plan.argv
    assert "partymimic.evaluate" in argv and "--watch" not in argv
    assert argv[argv.index("--ckpt") + 1] == gpu.settings["checkpoints"]["baseline"]
    assert argv[argv.index("--out") + 1] == str(gpu.output / "evaluation.json")
    assert argv[argv.index("--record") + 1] == str(gpu.output / "replay.npz")
    assert plan.outputs == ("evaluation.json", "replay.npz")


@pytest.mark.parametrize(
    "options",
    [
        {"seed": True},
        {"num_envs": 0},
        {"iterations": 12001},
        {"num_envs": 4097},
        {"iterations": "200; echo unexpected"},
        {"python": "python3"},
        {"resume": "baseline", "init": "baseline"},
        {"resume": "../last.pt"},
        {"init": "not_allowed"},
        {"pipeline": True},
        {"robot": "g1"},
    ],
)
def test_training_rejects_user_paths_flags_types_and_excessive_budgets(gpu, options):
    with pytest.raises(ValueError):
        pm.train(replace(gpu, options=options))


def test_gpu_validation_and_trusted_checkpoints(gpu):
    for options in ({"checkpoint": "../bad.pt"}, {"checkpoint": "baseline", "record": "yes"}):
        with pytest.raises(ValueError):
            pm.evaluate(replace(gpu, options=options))
    with pytest.raises(ValueError):
        pm.train(replace(gpu, resource="cpu:0"))
    with pytest.raises(ValueError):
        pm.train(replace(gpu, settings=gpu.settings | {"max_num_envs": 10}))
    unsafe = gpu.asset / "last.pt"
    unsafe.write_bytes(b"untrusted")
    check = gpu.settings | {"checkpoints": {"baseline": str(unsafe)}}
    with pytest.raises(ValueError):
        pm.evaluate(replace(gpu, settings=check, options={"checkpoint": "baseline"}))
    np.savez(gpu.asset / "x.npz", body_pos_w=np.array([{}], dtype=object))
    with pytest.raises(ValueError):
        pm.train(gpu)


def test_cpu_worker_runs_registered_prepare_and_stores_verified_receipts(cpu, tmp_path):
    """Exercise controller → worker → isolated converter → durable artifact receipts."""
    import secrets
    import time

    from fastapi.testclient import TestClient

    from hhtools.remote.api import PREFIX, Settings, create_app
    from hhtools.remote.auth import token_digest
    from hhtools.remote.worker import Worker, WorkerConfig

    user_token, worker_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    auth = {"Authorization": "Bearer " + user_token}
    expires = int(time.time()) + 300
    app = create_app(
        Settings(
            database=tmp_path / "jobs.sqlite",
            credentials=[
                dict(
                    project="demo",
                    subject="user",
                    role="user",
                    expires_at=expires,
                    token_sha256=token_digest(user_token),
                ),
                dict(
                    project="demo",
                    subject="worker",
                    role="worker",
                    expires_at=expires,
                    token_sha256=token_digest(worker_token),
                    resources=["cpu:0"],
                ),
            ],
            projects={"demo": {"tasks": {"prepare": ["source"]}}},
        )
    )
    root = tmp_path / "artifacts"
    root.mkdir()
    config = WorkerConfig(
        project="demo",
        worker_id="worker",
        resource="cpu:0",
        server="http://127.0.0.1",
        token_file=tmp_path / "unused",
        state_dir=tmp_path / "private",
        artifact_root=root,
        min_free_bytes=0,
        tasks={"prepare": {"assets": {"source": cpu.asset}, "settings": cpu.settings}},
    )
    with TestClient(
        app,
        base_url=config.server + PREFIX + "/",
        headers={"Authorization": "Bearer " + worker_token},
    ) as http:
        job = http.post(
            "jobs",
            headers=auth | {"Idempotency-Key": "first"},
            json={"kind": "prepare", "asset_id": "source"},
        ).json()
        worker = Worker(config, http)
        worker.identify()
        assert worker.once()
        report = http.get("jobs/" + job["id"], headers=auth).json()
        assert report["status"] == "succeeded", report["error_code"]
        assert {a["id"] for a in report["artifacts"]} == {"input.npz", "manifest.json"}
        for receipt in report["artifacts"]:
            data = (root / "demo" / job["id"] / receipt["id"]).read_bytes()
            assert receipt["sha256"] == hashlib.sha256(data).hexdigest()
        assert not worker.once()


def _record_plan(cpu, gpu):
    return pm.evaluate(
        replace(
            gpu,
            settings=gpu.settings | {"mjcf": cpu.settings["mjcf"]},
            options={"record": True, "checkpoint": "baseline"},
        )
    )


def _write_record(gpu, **changes):
    """Pinned evaluator layout (control steps, environments, coordinates)."""
    gpu.output.mkdir()
    arrays = {
        "names": np.array(["input"]),
        "clip_start": np.array([0]),
        "clip_len": np.array([26]),
        "f": np.arange(4)[:, None],
        "alive": np.array([[True], [True], [True], [False]]),
        "root_p": np.arange(12, dtype="f4").reshape(4, 1, 3),
        "root_quat": np.tile([0.8, 0.0, 0.6, 0.0], (4, 1, 1)),
        "q": np.arange(112, dtype="f4").reshape(4, 1, 28) / 100,
        "ref_q": np.full((26, 28), -1.0),
    }
    arrays["q"][3] = np.nan  # A finished environment is never a replay frame.
    np.savez_compressed(gpu.output / "replay.npz", **(arrays | changes))


def test_record_single_exports_live_simulated_states_at_control_rate(cpu, gpu):
    plan = _record_plan(cpu, gpu)
    assert plan.outputs == ("evaluation.json", "replay.npz", "motion.npz")
    assert plan.finalize is not None
    _write_record(gpu)
    replay = gpu.output / "replay.npz"
    original = replay.read_bytes()
    plan.finalize(gpu.output)
    assert replay.read_bytes() == original
    with np.load(gpu.output / "motion.npz", allow_pickle=False) as result:
        assert result["dof_names"].tolist() == _NAMES
        assert result["sample_rate"].item() == result["fps"].item() == 50
        assert result["root_quat_format"].item() == "xyzw"
        pose = result["joint_q"]
        assert pose.shape == (3, 35) and np.isfinite(pose).all()
        np.testing.assert_array_equal(pose[:, :3], np.arange(9).reshape(3, 3))
        np.testing.assert_allclose(pose[0, 3:7], [0, 0.6, 0, 0.8])
        np.testing.assert_allclose(pose[:, 7:], np.arange(84).reshape(3, 28) / 100)
    with pytest.raises(FileExistsError):
        plan.finalize(gpu.output)


def test_record_rtc_loader_reorders_real_joint_columns_without_rendering(cpu, gpu):
    pytest.importorskip("aiortc")
    mj = pytest.importorskip("mujoco")
    from hhtools.rtc.scene import load_trajectory

    plan = _record_plan(cpu, gpu)
    _write_record(gpu, alive=np.array([[True], [False], [False], [False]]))
    plan.finalize(gpu.output)
    children = "".join(
        f'<body><joint name="{name}"/><geom type="sphere" size=".02"/></body>'
        for name in reversed(_NAMES)
    )
    model = mj.MjModel.from_xml_string(
        '<mujoco><worldbody><body><freejoint/><geom type="sphere" size=".1"/>'
        + children
        + "</body></worldbody></mujoco>"
    )
    poses, fps = load_trajectory(model, (gpu.output / "motion.npz").read_bytes())
    assert fps == 50 and poses.shape == (1, 35)
    np.testing.assert_allclose(poses[0, 3:7], [0.8, 0, 0.6, 0])
    np.testing.assert_allclose(poses[0, 7:], np.arange(27, -1, -1) / 100)


def test_record_library_and_disabled_recording_keep_native_behavior(cpu, gpu):
    settings = gpu.settings | {"mjcf": cpu.settings["mjcf"]}
    plan = pm.evaluate(replace(gpu, settings=settings, options={"checkpoint": "baseline"}))
    assert plan.outputs == ("evaluation.json",) and plan.finalize is None
    (gpu.asset / "second.npz").write_bytes((gpu.asset / "input.npz").read_bytes())
    batch = _record_plan(cpu, gpu)
    assert batch.outputs == ("evaluation.json", "replay.npz") and batch.finalize is None


@pytest.mark.parametrize(
    "changes",
    [
        {"names": np.array(["wrong"])},
        {"alive": np.ones((4, 2), dtype=bool)},
        {"alive": np.zeros((4, 1), dtype=bool)},
        {"alive": np.array([[True], [False], [True], [False]])},
        {"f": np.array([[0], [1], [1], [3]])},
        {"root_quat": np.zeros((4, 1, 4))},
        {"q": np.zeros((4, 1, 27))},
        {"clip_len": np.array([3])},
    ],
)
def test_record_invalid_rollout_never_publishes_preview(cpu, gpu, changes):
    plan = _record_plan(cpu, gpu)
    _write_record(gpu, **changes)
    with pytest.raises(ValueError):
        plan.finalize(gpu.output)
    assert not (gpu.output / "motion.npz").exists() and (gpu.output / "replay.npz").is_file()
