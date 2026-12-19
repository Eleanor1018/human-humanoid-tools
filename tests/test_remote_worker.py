"""Resource and child process checks. All children use this test's private session."""

from __future__ import annotations

import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from hhtools.remote import slots
from hhtools.remote.executor import Lease, _stop, execute
from hhtools.remote.motions import _export_motion, retarget
from hhtools.remote.tasks import Invocation, TaskContext
from hhtools.remote.worker import WorkerConfig

GPU = "GPU-12345678-1234-1234-1234-123456789abc"


def _lease(cancel=None, shutdown=None):
    def renew(beat):
        requested = cancel is not None and cancel(beat.stage)
        return SimpleNamespace(status="running", cancel_requested=requested)

    lease = Lease(secrets.token_urlsafe(32), 10, renew, shutdown)
    lease.interval = 0.08
    return lease


def _invoke(tmp_path, code, lease, *, timeout=6, device="", ready=lambda: True):
    return execute(
        lambda _: Invocation((sys.executable, "-c", code), ("result",)),
        TaskContext(tmp_path, tmp_path, {}, {}, "cpu:0"),
        lease,
        device=device,
        timeout=timeout,
        ready=ready,
    )


def test_admission_checks_three_samples_and_allocation(tmp_path, monkeypatch):
    card = slots.Allocation(gpu_uuid=GPU)
    calls = []

    def smi(index, query):
        assert index == "3"
        calls.append(query)
        return f"{GPU}, 23000, 5, 0" if query.startswith("--query-gpu") else ""

    monkeypatch.setattr(slots, "_query", smi)
    monkeypatch.setattr(slots, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0,1")
    assert not slots.admit(tmp_path, 1, "gpu:3", card)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", GPU)
    assert not slots.admit(tmp_path, 2**63, "gpu:3", card)
    assert not calls
    assert slots.admit(tmp_path, 1, "gpu:3", card)
    assert len(calls) == 6


@pytest.mark.parametrize(
    ("sample", "processes"),
    [
        ("GPU-other, 23000, 5, 0", ""),
        (f"{GPU}, 1024, 5, 0", ""),
        (f"{GPU}, 23000, 1024, 0", ""),
        (f"{GPU}, 23000, 5, 1", ""),
        (f"{GPU}, 23000, 5, 0", "911"),
        (f"{GPU}, 23000, 5, N/A", ""),
    ],
)
def test_gpu_rejects_wrong_busy_and_unknown_devices(monkeypatch, sample, processes):
    monkeypatch.setattr(
        slots, "_query", lambda _, q: sample if q.startswith("--query-gpu") else processes
    )
    assert not slots.available(slots.Allocation(gpu_uuid=GPU), "1")


@pytest.mark.parametrize(
    "url",
    [
        "http://remote.invalid",
        "http://@127.0.0.1",
        "https://x:0",
        "https://x:zz",
        "https://x?token=y",
        "https://x\\@bad",
    ],
)
def test_worker_rejects_ambiguous_urls(tmp_path, url):
    with pytest.raises(ValidationError):
        WorkerConfig(
            server=url,
            project="p",
            worker_id="node",
            token_file=tmp_path / "secret",
            tasks={"inspect": {"assets": {"a": tmp_path / "file"}}},
            artifact_root=tmp_path,
            state_dir=tmp_path / "state",
            resource="cpu:0",
        )


def test_no_secrets_in_child_and_slot_rechecked(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_PRIVATE", "never")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0,1")
    samples = iter((False, True))
    result = _invoke(
        tmp_path,
        "import os,pathlib; assert 'TEST_PRIVATE' not in os.environ; "
        "pathlib.Path('result').write_text(os.environ['CUDA_VISIBLE_DEVICES'])",
        _lease(),
        device=GPU,
        ready=lambda: next(samples),
    )
    assert result.status == "succeeded"
    assert (tmp_path / "result").read_text() == GPU
    assert result.artifacts[0].size_bytes == len(GPU)


@pytest.mark.parametrize("reason", ["timeout", "shutdown", "cancel"])
def test_stop_is_terminal_and_child_is_reaped(tmp_path, reason):
    stop = threading.Event()

    def cancel(stage):
        if stage == "executing" and (tmp_path / "child").exists():
            if reason == "shutdown":
                stop.set()
            return reason == "cancel"
        return False

    result = _invoke(
        tmp_path,
        "import time,os,pathlib; "
        "pathlib.Path('child').write_text(str(os.getpid())); time.sleep(45)",
        _lease(cancel, stop),
        timeout=2 if reason == "timeout" else 8,
    )
    if reason == "cancel":
        assert result.status == "cancelled"
    else:
        assert result.error_code == ("TIMEOUT" if reason == "timeout" else "WORKER_SHUTDOWN")
    if os.name == "posix":
        with pytest.raises(ProcessLookupError):
            os.kill(int((tmp_path / "child").read_text()), 0)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_exit_of_leader_also_stops_live_descendants(tmp_path):
    p = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess,sys; "
            "subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])",
        ],
        start_new_session=True,
        cwd=tmp_path,
    )
    try:
        assert p.wait(timeout=10) == 0
        _stop(p)
        deadline = time.monotonic() + 2
        while True:
            try:
                os.killpg(p.pid, 0)
            except ProcessLookupError:
                break
            assert time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_output_rejection_has_distinct_error(tmp_path):
    result = _invoke(tmp_path, "open('result','wb').close()", _lease())
    assert result.error_code == "INVALID_OUTPUT"


def test_retarget_export_preserves_trajectory_but_hides_original(tmp_path):
    q = np.array([[0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.1]])
    np.savez(
        tmp_path / "original.npz",
        joint_q=q,
        dof_names=["j"],
        meta_json="/private/input",
        clip_name="internal",
        sample_rate=30.0,
        root_quat_format="xyzw",
    )
    _export_motion(tmp_path)
    with np.load(tmp_path / "motion.npz", allow_pickle=False) as data:
        assert set(data.files) == {"joint_q", "dof_names", "root_quat_format", "sample_rate"}
        np.testing.assert_array_equal(data["joint_q"], q)


def test_only_named_worker_solvers_can_be_selected(tmp_path, monkeypatch):
    clip = tmp_path / "clip.bvh"
    clip.touch()
    params = dict(
        asset=clip,
        output=tmp_path,
        resource="cpu:0",
        settings={
            "robot": "rp1",
            "alternatives": {"gmr": {"robot": "g1_29dof", "skeleton": "lafan1"}},
        },
    )
    with pytest.raises(ValueError):
        retarget(TaskContext(**params, options={"backend": "unregistered"}))
    monkeypatch.setenv("HHTOOLS_ALLOWED_SOLVER_PLUGINS", "gmr")
    invocation = retarget(TaskContext(**params, options={"backend": "gmr"}))
    assert "g1_29dof" in invocation.argv and "plugins" in invocation.argv
    with pytest.raises(ValueError):
        retarget(TaskContext(**params, options={"backend": "gmr", "limit_frames": 1}))
