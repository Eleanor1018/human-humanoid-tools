"""An independently installed v1 worker task, including legacy robot NPZ fixtures."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from importlib import metadata
from pathlib import Path

import numpy as np
import pytest

from hhtools.remote.tasks import TaskContext

_EXAMPLE = Path(__file__).parents[2] / "examples" / "plugins" / "clip_stats"


@pytest.fixture
def example():
    # Avoid populating sys.modules with the source module before testing the actual installation.
    spec = importlib.util.spec_from_file_location("_clip_stats", _EXAMPLE / "hhtools_clip_stats.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _clip():
    return np.array(
        [
            [0, 0, 1, 0, 0, 0, 1, 0.25, 0.75],
            [3, 4, 1, 0, 0, 0, -1, -0.25, 0.15],
            [3, 4, 3, 0, 0, 1, 0, 0, 0.25],
        ],
        dtype=np.float32,
    )


@pytest.mark.parametrize(
    "key,rate", [("joint_q", "sample_rate"), ("qpos", "fps"), ("q", "framerate")]
)
def test_npz_compatibility(example, tmp_path, key, rate):
    source = tmp_path / "clip.npz"
    q = _clip()
    fmt = "xyzw" if key == "joint_q" else "wxyz"
    if fmt == "wxyz":
        q[:, 3:7] = q[:, [6, 3, 4, 5]]
    np.savez_compressed(
        source,
        **{key: np.asfortranarray(q), rate: [20]},
        dof_names=np.array([b"knee", b"hip"]),
        root_quat_format=fmt,
    )
    summary = example.summarize(source)
    assert summary["schema"] == "hhtools.clip_stats.v1"
    assert summary["units"] == {"length": "m", "angle": "rad", "time": "s", "sample_rate": "Hz"}
    assert summary["source_array"] == key
    assert summary["sample_rate_hz"] == 20
    assert summary["duration_s"] == pytest.approx(0.1)
    assert summary["dof_names"] == ["knee", "hip"]
    assert summary["root_path_m"] == 7
    assert summary["root_displacement_m"] == pytest.approx(math.sqrt(29))
    assert summary["root_range_xyz_m"] == [3, 4, 2]
    assert summary["root_rotation_path_rad"] == pytest.approx(math.pi)
    assert summary["joint_range_rad"] == pytest.approx([0.5, 0.6])


def test_single_frame_and_missing_legacy_fields(example, tmp_path):
    source = tmp_path / "old.npz"
    np.savez(source, joint_q=_clip()[:1])
    summary = example.summarize(source)
    for field in ("duration_s", "sample_rate_hz", "dof_names"):
        assert summary[field] is None
    assert summary["root_path_m"] == summary["root_rotation_path_rad"] == 0
    assert summary["joint_range_rad"] == [0, 0]
    np.savez(source, joint_q=_clip()[:1], sample_rate=30.0)
    assert example.summarize(source)["duration_s"] == 0


@pytest.mark.parametrize(
    "override",
    [
        {"joint_q": np.empty((0, 9))},
        {"joint_q": np.zeros((3, 9))},
        {"joint_q": np.ones((3, 6))},
        {"joint_q": np.full((3, 9), np.nan)},
        {"joint_q": np.array([{}], dtype=object)},
        {"fps": 0},
        {"root_quat_format": "bad"},
        {"root_coord_count": 6},
        {"dof_names": ["knee", "knee"]},
    ],
)
def test_invalid_npz(example, tmp_path, override):
    source = tmp_path / "bad.npz"
    np.savez(source, **({"joint_q": _clip()} | override))
    with pytest.raises(ValueError):
        example.summarize(source)


def test_oversized_header_rejected_before_allocation(example, tmp_path):
    import io
    from zipfile import ZipFile

    source = tmp_path / "oversize.npz"
    header = io.BytesIO()
    np.lib.format.write_array_header_1_0(
        header, {"shape": (2**30, 8), "fortran_order": False, "descr": "<f8"}
    )
    with ZipFile(source, "w") as archive:
        archive.writestr("joint_q.npy", header.getvalue())
    with pytest.raises(ValueError, match="size"):
        example.summarize(source)


def test_factory_rejects_options_and_preserves_existing_results(example, tmp_path):
    source = tmp_path / "dummy input.npz"
    np.savez(source, joint_q=_clip())
    ctx = TaskContext(source, tmp_path, {}, {}, "cpu:0")
    for change in (
        {"options": {"command": "other"}},
        {"settings": {"source": "other"}},
        {"resource": "gpu:1"},
        {"asset": tmp_path},
    ):
        with pytest.raises(ValueError):
            example.factory(replace(ctx, **change))
    invocation = example.factory(ctx)
    assert invocation.outputs == ("stats.json",)
    assert invocation.environment == {}
    assert invocation.argv[:2] == (sys.executable, "-I")
    output = tmp_path / "stats.json"
    output.write_text("existing", encoding="utf-8")
    result = subprocess.run(
        invocation.argv, cwd=tmp_path, capture_output=True, timeout=30, check=False
    )
    assert result.returncode != 0 and output.read_text() == "existing"


def test_install_discover_execute_and_verify_receipt(tmp_path, monkeypatch):
    """Build in a disposable directory, then run a real child via the in-process control API."""
    pytest.importorskip("fastapi")
    pytest.importorskip("setuptools", minversion="72")
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("offline example install uses uv")

    from fastapi.testclient import TestClient

    from hhtools.remote.api import PREFIX, Settings, create_app
    from hhtools.remote.auth import token_digest
    from hhtools.remote.worker import Worker, WorkerConfig

    project = tmp_path / "example"
    target = tmp_path / "site"
    shutil.copytree(
        _EXAMPLE, project, ignore=shutil.ignore_patterns("*.egg-info", "build", "__pycache__")
    )
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--python",
            sys.executable,
            "--offline",
            "--no-build-isolation",
            "--no-deps",
            "--target",
            str(target),
            str(project),
        ],
        check=True,
        timeout=60,
    )
    monkeypatch.syspath_prepend(str(target))
    matches = metadata.entry_points(group="hhtools.tasks.v1", name="clip_stats")
    assert len(matches) == 1
    assert next(iter(matches)).value == "hhtools_clip_stats:factory"

    asset = tmp_path / "robot clip.npz"
    np.savez_compressed(
        asset,
        joint_q=_clip(),
        dof_names=["knee", "hip"],
        sample_rate=30.0,
        hhtools_export="retarget_v1",
        root_coord_count=7,
        root_quat_format="xyzw",
    )
    user, worker = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    credentials = [
        dict(
            project="demo",
            subject=role,
            role=role,
            token_sha256=token_digest(token),
            expires_at=int(time.time()) + 300,
            resources=slots,
        )
        for role, token, slots in (("user", user, []), ("worker", worker, ["cpu:0"]))
    ]
    settings = Settings(
        database=tmp_path / "jobs.sqlite",
        credentials=credentials,
        projects={
            "demo": {
                "tasks": {"clip_stats": ["walk"]},
                "plugins": {"clip_stats": next(iter(matches)).load().manifest},
            }
        },
    )
    output = tmp_path / "results"
    output.mkdir()
    cfg = WorkerConfig(
        server="http://127.0.0.1",
        project="demo",
        worker_id="worker",
        resource="cpu:0",
        artifact_root=output,
        state_dir=tmp_path / "state",
        token_file=tmp_path / "unused",
        tasks={"clip_stats": {"assets": {"walk": asset}}},
    )
    with TestClient(create_app(settings), base_url="http://127.0.0.1" + PREFIX + "/") as client:
        client.headers["Authorization"] = "Bearer " + user
        response = client.post(
            "jobs",
            json={"kind": "clip_stats", "asset_id": "walk"},
            headers={"Idempotency-Key": "stats-1"},
        )
        assert response.status_code == 202, response.text
        job_id = response.json()["id"]
        client.headers["Authorization"] = "Bearer " + worker
        runner = Worker(cfg, client)
        runner.identify()
        assert runner.once()
        client.headers["Authorization"] = "Bearer " + user
        job = client.get("jobs/" + job_id).json()
    assert job["status"] == "succeeded", job
    data = (output / "demo" / job_id / "stats.json").read_bytes()
    assert job["artifacts"] == [
        {"id": "stats.json", "size_bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    ]
    assert json.loads(data)["frames"] == 3
    assert not runner.pending.exists()
