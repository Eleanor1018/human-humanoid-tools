"""Tests for frax_contact_mode validation and forwarding in Web routes."""

from __future__ import annotations

import shlex
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from hhtools.analysis import result_diagnostics  # noqa: E402
from hhtools.application import retarget as retarget_app  # noqa: E402
from hhtools.application.state import Job, SessionState, _snapshot_job_request  # noqa: E402
from hhtools.contracts.legacy_jobs import build_job_spec, normalize_job_spec  # noqa: E402
from hhtools.io import export_bundle, r2r_export_bundle, scene_serialize  # noqa: E402
from hhtools.retarget import calibration as calibration_mod  # noqa: E402
from hhtools.retarget import frax_backend as frax_backend_mod  # noqa: E402
from hhtools.retarget import robot_to_robot as r2r_mod  # noqa: E402
from hhtools.robot import registry as robot_registry  # noqa: E402
from hhtools.robot import retarget_profile  # noqa: E402
from hhtools.services import motion_library_links, r2r_upload_resolve  # noqa: E402
from hhtools.services import routing as routing_mod  # noqa: E402
from hhtools.services.job_scheduler import JobScheduler  # noqa: E402
from hhtools.web.server import batch_runtime, r2r_runtime  # noqa: E402
from hhtools.web.server.job_runtime import WebJobRuntime  # noqa: E402
from hhtools.web.server.routes import batch as batch_routes  # noqa: E402
from hhtools.web.server.routes import h2r as h2r_routes  # noqa: E402
from hhtools.web.server.routes import jobs as job_routes  # noqa: E402
from hhtools.web.server.routes import r2r as r2r_routes  # noqa: E402


class _SyncJobs:
    """Minimal synchronous job runtime for route-level forwarding tests."""

    def __init__(self, state: SessionState) -> None:
        self._state = state
        self._runtime = WebJobRuntime(
            state,
            JobScheduler(),
            max_retained_jobs=16,
            job_ttl_seconds=60.0,
        )
        self.jobs: dict[str, Job] = {}

    def schedule(
        self,
        kind: str,
        request: dict[str, Any],
        target,
        args: tuple[Any, ...] = (),
        *,
        parent_job_id: str | None = None,
        reservation: Any = None,
    ) -> Job:
        del reservation
        job_id = f"job-{len(self.jobs) + 1}"
        job = Job(
            id=job_id,
            kind=kind,
            request=_snapshot_job_request(request),
            parent_job_id=parent_job_id,
        )
        self.jobs[job_id] = job
        self._state.jobs[job_id] = job
        target(job, *args)
        return job

    def get(self, job_id: str) -> Job | None:
        return self.jobs.get(job_id)

    def reserve_slot(self) -> SimpleNamespace:
        return SimpleNamespace(cancel=lambda: None)

    def cli_reproduction(self, kind: str, request: dict[str, Any]) -> dict[str, Any]:
        return self._runtime.cli_reproduction(kind, request)

    def config_payload(self, job: Job | None, stored: dict[str, Any] | None) -> dict[str, Any]:
        del job, stored
        return {}

    def record(self, job: Job) -> dict[str, Any]:
        return {"id": job.id, "kind": job.kind, "status": job.status}

    def prune_locked(self, now: float) -> None:
        del now

    def scheduler_payload(self) -> dict[str, Any]:
        return {}

    def stored_record(self, record: dict[str, Any]) -> dict[str, Any]:
        return record


def _make_fake_model(name: str, root: Path) -> SimpleNamespace:
    urdf = root / f"{name}.urdf"
    urdf.write_text(
        '<robot><link name="foot"><collision><geometry><sphere radius="0.03"/>'
        '</geometry></collision></link></robot>',
        encoding="utf-8",
    )
    preset = SimpleNamespace(
        name=name,
        urdf_path=urdf,
        root_dir=root,
        ik_map={"left_ankle": "foot"},
        feet=(),
        meta={},
        has_urdf=True,
    )
    return SimpleNamespace(preset=preset, mujoco_model=object())


def _make_fake_motion(
    name: str = "clip",
    *,
    terrain: Any = None,
    objects: tuple[Any, ...] = (),
) -> SimpleNamespace:
    return SimpleNamespace(name=name, framerate=30.0, terrain=terrain, objects=objects, meta={})


def _make_fake_retargeted() -> SimpleNamespace:
    return SimpleNamespace(num_frames=4, sample_rate=30.0, meta={})


def _make_fake_frax_pipeline(captured_configs: list[Any]):
    """Build a terminal ``FraxPipeline`` fake that records resolved ``FraxConfig`` objects."""

    class _FakeFraxPipeline:
        def __init__(self, *args, frax_config=None, **kwargs) -> None:
            del args, kwargs
            captured_configs.append(frax_config)

        def run(self, motion, progress_callback=None):
            del motion
            if progress_callback is not None:
                progress_callback(0, 4)
                progress_callback(4, 4)
            return _make_fake_retargeted()

    return _FakeFraxPipeline


def _make_legacy_retarget_single(seen: list[str]):
    """Build a legacy ``_retarget_single`` fake without ``frax_contact_mode``."""

    def _legacy_retarget_single(
        model,
        robot_name,
        motion,
        reference,
        backend,
        ik_iters,
        human_height,
        limit_frames,
        job,
        *,
        state=None,
        foot_clamp_anti_penetration=False,
        frax_profile=None,
        hand_retarget_mode=None,
        window_repair=False,
    ):
        del (
            model,
            robot_name,
            motion,
            reference,
            ik_iters,
            human_height,
            limit_frames,
            job,
            state,
            foot_clamp_anti_penetration,
            frax_profile,
            hand_retarget_mode,
            window_repair,
        )
        seen.append(str(backend))
        return _make_fake_retargeted()

    return _legacy_retarget_single


def _make_legacy_r2r(seen: list[str]):
    """Build a legacy ``retarget_robot_to_robot`` fake without ``frax_contact_mode``."""

    def _legacy_r2r(
        source_model,
        target_model,
        *,
        calibrated_joint_q,
        source_motion,
        backend=None,
        ik_iterations=24,
        progress_callback=None,
        frax_profile=None,
        window_repair=False,
    ):
        del (
            source_model,
            target_model,
            calibrated_joint_q,
            source_motion,
            ik_iterations,
            progress_callback,
            frax_profile,
            window_repair,
        )
        seen.append(str(backend))
        return _make_fake_retargeted()

    return _legacy_r2r


def _build_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Mount H2R, batch, R2R, and replay routes onto an isolated FastAPI app."""
    source_root = tmp_path / "sources"
    save_dir = tmp_path / "save"
    upload_root = tmp_path / "uploads"
    export_root = tmp_path / "exports"
    library_dir = tmp_path / "library"
    for directory in (source_root, save_dir, upload_root, export_root, library_dir):
        directory.mkdir(parents=True, exist_ok=True)

    clip_path = library_dir / "clip.npz"
    clip_path.write_bytes(b"fake-npz")

    state = SessionState(
        source_root=source_root,
        save_dir=save_dir,
        upload_root=upload_root,
        export_root=export_root,
    )
    g1_model = _make_fake_model("g1_29dof", tmp_path)
    src_model = _make_fake_model("src_bot", tmp_path)
    tgt_model = _make_fake_model("tgt_bot", tmp_path)
    state.robots["g1_29dof"] = g1_model
    state.robots["src_bot"] = src_model
    state.robots["tgt_bot"] = tgt_model

    fake_motion = _make_fake_motion("clip")
    state.motions["tok-h2r"] = {
        "motion": fake_motion,
        "source_path": str(clip_path),
        "library_entry": None,
    }
    state.r2r_sources["tok-r2r"] = {
        "source_robot": "src_bot",
        "motion": fake_motion,
        "source_path": str(clip_path),
        "clip_dir": str(clip_path.parent),
        "has_scene": False,
        "stem": "r2r_clip",
        "upload_profile": "mimic",
    }

    jobs = _SyncJobs(state)
    uploads = SimpleNamespace(store=None)

    def _register_motion(
        motion: Any,
        dataset: str | None,
        origin: str,
        *,
        library_entry: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        del dataset, origin
        token = f"replay-tok-{len(state.motions) + 1}"
        state.motions[token] = {
            "motion": motion,
            "source_path": (library_entry or {}).get("source_path") or str(clip_path),
            "library_entry": library_entry,
        }
        return {"token": token}

    motion_ops = SimpleNamespace(register_motion=_register_motion)
    robot_ops = SimpleNamespace(serialize_and_store_robot=lambda name: None)

    app = FastAPI()
    h2r_ops = h2r_routes.register_h2r_routes(app, state=state, jobs=jobs)
    batch_ops = batch_routes.register_batch_routes(app, state=state, jobs=jobs)
    r2r_routes.register_r2r_routes(app, state=state, jobs=jobs, uploads=uploads)
    job_routes.register_job_routes(
        app,
        state=state,
        jobs=jobs,
        motion_operations=motion_ops,
        robot_operations=robot_ops,
        h2r_operations=h2r_ops,
        batch_operations=batch_ops,
    )

    cal_path = tmp_path / "cal.yaml"
    cal_path.write_text("joints: {}\n", encoding="utf-8")
    monkeypatch.setattr(
        calibration_mod,
        "resolve_preset_calibration_file",
        lambda preset, reference: cal_path,
    )
    monkeypatch.setattr(
        robot_registry,
        "get",
        lambda name: state.robots[name].preset,
    )
    monkeypatch.setattr(
        retarget_profile,
        "default_human_height",
        lambda preset, reference: 1.7,
    )
    monkeypatch.setattr(
        h2r_routes,
        "_build_h2r_result_preview_bundle",
        lambda *args, **kwargs: ({}, {}, {}, None),
    )
    monkeypatch.setattr(scene_serialize, "_scaled_overlay_foot_z", lambda scaled, idx: 0.0)

    def _fake_write_export(ret, model, motion, out_dir, **kwargs) -> Path:
        del ret, model, motion, kwargs
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "clip.csv"
        out.write_text("t\n0\n", encoding="utf-8")
        return out

    monkeypatch.setattr(h2r_routes, "_write_export", _fake_write_export)
    monkeypatch.setattr(batch_runtime, "_write_export", _fake_write_export)
    monkeypatch.setattr(
        batch_runtime,
        "_load_batch_motion",
        lambda *args, **kwargs: fake_motion,
    )
    monkeypatch.setattr(motion_library_links, "candidate_search_roots", lambda: [])
    monkeypatch.setattr(retarget_app, "_require_frax_package", lambda: None)
    monkeypatch.setattr(calibration_mod, "load_calibration", lambda path: SimpleNamespace())
    monkeypatch.setattr(
        retarget_profile,
        "resolve_retarget_scaler_config",
        lambda *args, **kwargs: object(),
    )
    monkeypatch.setattr(
        export_bundle,
        "zip_directory",
        lambda out_dir, out_name, compress=False: out_dir.parent / f"{out_name}.zip",
    )
    monkeypatch.setattr(job_routes, "_load_motion_file", lambda path, **kwargs: fake_motion)
    monkeypatch.setattr(
        r2r_upload_resolve,
        "_is_robot_export_trajectory",
        lambda path: False,
    )

    monkeypatch.setattr(r2r_mod, "load_r2r_calibration", lambda *args, **kwargs: {"j0": 0.0})
    monkeypatch.setattr(
        r2r_mod,
        "load_source_trajectory",
        lambda *args, **kwargs: SimpleNamespace(joint_q=(), dof_names=(), framerate=30.0),
    )
    monkeypatch.setattr(
        r2r_mod,
        "source_trajectory_to_motion",
        lambda *args, **kwargs: fake_motion,
    )
    monkeypatch.setattr(r2r_routes, "_require_frax_package", lambda: None)
    monkeypatch.setattr(r2r_routes, "_require_newton_package", lambda: None)
    monkeypatch.setattr(r2r_routes, "_join_robot_prewarm", lambda *args, **kwargs: None)
    monkeypatch.setattr(r2r_runtime, "_require_frax_package", lambda: None)
    monkeypatch.setattr(r2r_runtime, "_require_newton_package", lambda: None)
    monkeypatch.setattr(r2r_runtime, "_join_robot_prewarm", lambda *args, **kwargs: None)
    monkeypatch.setattr(r2r_routes, "_compute_r2r_scaled_preview", lambda *args, **kwargs: {})
    monkeypatch.setattr(r2r_routes, "_anchor_scaled_preview_to_ik_root", lambda *args, **kwargs: {})
    monkeypatch.setattr(r2r_export_bundle, "r2r_entry_has_scene", lambda *args, **kwargs: False)
    monkeypatch.setattr(scene_serialize, "serialize_robot_trajectory", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        result_diagnostics,
        "build_result_diagnostics",
        lambda *args, **kwargs: {},
    )
    monkeypatch.setattr(r2r_routes, "_write_r2r_export", _fake_write_export)
    monkeypatch.setattr(r2r_runtime, "_write_r2r_export", _fake_write_export)

    return {
        "client": TestClient(app),
        "state": state,
        "jobs": jobs,
        "clip_path": clip_path,
        "h2r_ops": h2r_ops,
        "batch_ops": batch_ops,
    }


@pytest.mark.parametrize(
    ("raw_mode", "expected_mode"),
    [
        ("support", "support"),
        ("  SUPPORT  ", "support"),
        ("off", "off"),
        ("hierarchical", "hierarchical"),
    ],
)
def test_h2r_retarget_forwards_and_replays_frax_contact_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_mode: str,
    expected_mode: str,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    calls: list[dict[str, Any]] = []

    def _fake_retarget_single(*args, **kwargs):
        del args
        calls.append(dict(kwargs))
        return _make_fake_retargeted()

    monkeypatch.setattr(h2r_routes, "_retarget_single", _fake_retarget_single)

    resp = harness["client"].post(
        "/api/retarget",
        json={
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_contact_mode": raw_mode,
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    job = harness["jobs"].get(job_id)
    assert job is not None
    assert job.status == "done"
    assert job.request["frax_contact_mode"] == expected_mode
    assert job.result is not None
    assert job.result["frax_contact_mode"] == expected_mode
    assert len(calls) == 1
    assert calls[0]["frax_contact_mode"] == expected_mode

    replay_resp = harness["client"].post("/api/jobs/replay", json={"job_id": job_id})
    assert replay_resp.status_code == 200
    replay_body = replay_resp.json()
    assert replay_body["spec"]["request"]["frax_contact_mode"] == expected_mode
    replayed_job = harness["jobs"].get(replay_body["job_id"])
    assert replayed_job is not None
    assert replayed_job.status == "done"
    assert replayed_job.request["frax_contact_mode"] == expected_mode
    assert replayed_job.result is not None
    assert replayed_job.result["frax_contact_mode"] == expected_mode
    assert len(calls) == 2
    assert calls[1]["frax_contact_mode"] == expected_mode


def test_h2r_retarget_omits_none_contact_mode_for_legacy_fake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    seen: list[str] = []
    monkeypatch.setattr(h2r_routes, "_retarget_single", _make_legacy_retarget_single(seen))

    for payload in (
        {"robot": "g1_29dof", "motion_token": "tok-h2r", "backend": "frax"},
        {
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_contact_mode": None,
        },
    ):
        resp = harness["client"].post("/api/retarget", json=payload)
        assert resp.status_code == 200
        job = harness["jobs"].get(resp.json()["job_id"])
        assert job is not None
        assert job.status == "done"
        assert "frax_contact_mode" not in job.request
        assert job.result is not None
        assert "frax_contact_mode" not in job.result

    assert seen == ["frax", "frax"]


def test_h2r_retarget_validation_and_backend_choice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        h2r_routes,
        "_retarget_single",
        lambda *args, **kwargs: (calls.append(dict(kwargs)), _make_fake_retargeted())[1],
    )

    for bad_payload in (
        {
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "newton",
            "frax_contact_mode": "support",
        },
        {
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "newton",
            "frax_contact_mode": "off",
        },
        {
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_profile": "legacy",
            "frax_contact_mode": "support",
        },
        {
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_contact_mode": "",
        },
        {
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_contact_mode": "invalid",
        },
    ):
        resp = harness["client"].post("/api/retarget", json=bad_payload)
        assert resp.status_code == 422

    # Unspecified backend still respects default_backend_for_motion.
    monkeypatch.setattr(h2r_routes, "default_backend_for_motion", lambda has_scene: "newton")
    resp = harness["client"].post(
        "/api/retarget",
        json={"robot": "g1_29dof", "motion_token": "tok-h2r", "frax_contact_mode": "support"},
    )
    assert resp.status_code == 422
    assert calls == []

    # Explicit legacy profile + contact_mode='off' is permitted.
    resp = harness["client"].post(
        "/api/retarget",
        json={
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_profile": "legacy",
            "frax_contact_mode": "off",
        },
    )
    assert resp.status_code == 200
    assert calls[-1]["frax_profile"] == "legacy"
    assert calls[-1]["frax_contact_mode"] == "off"

    # Imported JobSpec replay normalizes and forwards frax_contact_mode.
    imported_resp = harness["client"].post(
        "/api/jobs/replay",
        json={
            "schema_version": 1,
            "kind": "retarget",
            "request": {
                "robot": "g1_29dof",
                "source_path": str(harness["clip_path"]),
                "backend": "frax",
                "frax_contact_mode": "  SUPPORT ",
            },
        },
    )
    assert imported_resp.status_code == 200
    assert imported_resp.json()["spec"]["request"]["frax_contact_mode"] == "support"
    assert calls[-1]["frax_contact_mode"] == "support"

    # Worker-side guard rejects legacy + enabled contact_mode even outside Pydantic parsing.
    worker_job = Job(id="worker-legacy-guard", kind="retarget", request={})
    harness["h2r_ops"].run_retarget_job(
        worker_job,
        {
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_profile": "legacy",
            "frax_contact_mode": "support",
        },
    )
    assert worker_job.status == "error"
    assert "legacy" in (worker_job.error or "")


def test_h2r_batch_forwards_validates_and_replays_frax_contact_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    frax_configs: list[Any] = []
    scene_configs: list[Any] = []

    class _FakeFraxSceneConfig:
        @classmethod
        def from_profile(cls, profile: str) -> SimpleNamespace:
            return SimpleNamespace(profile=profile)

    class _FakeFraxScenePipeline:
        def __init__(self, frax_config: Any) -> None:
            scene_configs.append(frax_config)

        @classmethod
        def from_calibration(cls, *args, frax_config=None, **kwargs):
            del args, kwargs
            return cls(frax_config)

        def run(self, motion, progress_callback=None):
            del motion, progress_callback
            return _make_fake_retargeted()

    monkeypatch.setattr(
        frax_backend_mod,
        "FraxPipeline",
        _make_fake_frax_pipeline(frax_configs),
        raising=False,
    )
    monkeypatch.setattr(frax_backend_mod, "FraxSceneConfig", _FakeFraxSceneConfig, raising=False)
    monkeypatch.setattr(
        frax_backend_mod,
        "FraxScenePipeline",
        _FakeFraxScenePipeline,
        raising=False,
    )

    entry = {
        "dataset": "amass",
        "folder_label": "amass",
        "sequence_id": "clip.npz",
        "source_path": str(harness["clip_path"]),
        "stem": "clip",
    }

    for bad_payload in (
        {
            "robot": "g1_29dof",
            "backend": "newton",
            "frax_contact_mode": "support",
            "entries": [entry],
        },
        {
            "robot": "g1_29dof",
            "backend": "frax",
            "frax_profile": "legacy",
            "frax_contact_mode": "support",
            "entries": [entry],
        },
        {"robot": "g1_29dof", "backend": "frax", "frax_contact_mode": "", "entries": [entry]},
        {"robot": "g1_29dof", "backend": "frax", "frax_contact_mode": "bad", "entries": [entry]},
        {"robot": "g1_29dof", "backend": "frax", "frax_contact_mode": True, "entries": [entry]},
    ):
        resp = harness["client"].post("/api/batch/retarget", json=bad_payload)
        assert resp.status_code == 422

    monkeypatch.setattr(batch_routes, "default_ik_backend", lambda: "newton")
    resp = harness["client"].post(
        "/api/batch/retarget",
        json={"robot": "g1_29dof", "frax_contact_mode": "support", "entries": [entry]},
    )
    assert resp.status_code == 422
    assert frax_configs == []

    for raw_mode, expected_mode in (
        ("  Support ", "support"),
        ("off", "off"),
        ("hierarchical", "hierarchical"),
    ):
        resp = harness["client"].post(
            "/api/batch/retarget",
            json={
                "robot": "g1_29dof",
                "backend": "frax",
                "frax_contact_mode": raw_mode,
                "entries": [entry],
            },
        )
        assert resp.status_code == 200
        job_id = resp.json()["job_id"]
        job = harness["jobs"].get(job_id)
        assert job is not None
        assert job.status == "done"
        assert job.result is not None
        assert job.result["failures"] == []
        assert job.result["written"] == ["clip.csv"]
        assert job.request["frax_contact_mode"] == expected_mode
        assert frax_configs[-1].contact_mode == expected_mode
        assert frax_configs[-1]._contact_mode_implicit is False

        if expected_mode == "support":
            replay_resp = harness["client"].post("/api/jobs/replay", json={"job_id": job_id})
            assert replay_resp.status_code == 200
            replay_body = replay_resp.json()
            assert replay_body["spec"]["request"]["frax_contact_mode"] == "support"
            replayed_job = harness["jobs"].get(replay_body["job_id"])
            assert replayed_job is not None
            assert replayed_job.status == "done"
            assert replayed_job.request["frax_contact_mode"] == "support"
            assert frax_configs[-1].contact_mode == "support"

    # Omitting frax_contact_mode keeps the implicit EMR + support default.
    omitted_resp = harness["client"].post(
        "/api/batch/retarget",
        json={"robot": "g1_29dof", "backend": "frax", "entries": [entry]},
    )
    assert omitted_resp.status_code == 200
    omitted_job = harness["jobs"].get(omitted_resp.json()["job_id"])
    assert omitted_job is not None
    assert omitted_job.status == "done"
    assert "frax_contact_mode" not in omitted_job.request
    assert frax_configs[-1].profile == "emr"
    assert frax_configs[-1].contact_mode == "support"
    assert frax_configs[-1]._contact_mode_implicit is True

    # Scene clips forward 'off' to FraxScenePipeline and reject flat-only 'hierarchical'.
    scene_motion = _make_fake_motion("scene_clip", terrain=object())
    monkeypatch.setattr(
        batch_runtime,
        "_load_batch_motion",
        lambda *args, **kwargs: scene_motion,
    )
    scene_off = harness["client"].post(
        "/api/batch/retarget",
        json={
            "robot": "g1_29dof",
            "backend": "frax",
            "frax_contact_mode": "off",
            "entries": [entry],
        },
    )
    assert scene_off.status_code == 200
    scene_off_job = harness["jobs"].get(scene_off.json()["job_id"])
    assert scene_off_job is not None
    assert scene_off_job.status == "done"
    assert scene_off_job.result is not None
    assert scene_off_job.result["failures"] == []
    assert scene_configs[-1].contact_mode == "off"

    scene_hier = harness["client"].post(
        "/api/batch/retarget",
        json={
            "robot": "g1_29dof",
            "backend": "frax",
            "frax_contact_mode": "hierarchical",
            "entries": [entry],
        },
    )
    assert scene_hier.status_code == 200
    scene_hier_job = harness["jobs"].get(scene_hier.json()["job_id"])
    assert scene_hier_job is not None
    assert scene_hier_job.status == "done"
    assert scene_hier_job.result is not None
    assert len(scene_hier_job.result["failures"]) == 1
    assert "flat-only" in scene_hier_job.result["failures"][0]["reason"]

    # Worker-side guard rejects legacy + enabled contact_mode for direct/replayed batch jobs.
    batch_worker_job = Job(id="batch-legacy-guard", kind="batch", request={})
    harness["batch_ops"].run_batch_job(
        batch_worker_job,
        {
            "robot": "g1_29dof",
            "backend": "frax",
            "frax_profile": "legacy",
            "frax_contact_mode": "support",
            "entries": [entry],
        },
    )
    assert batch_worker_job.status == "error"
    assert "legacy" in (batch_worker_job.error or "")


def test_h2r_batch_sequential_forwards_only_for_frax_and_omits_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    state = harness["state"]
    model = state.robots["g1_29dof"]
    motions = {
        "flat_clip": _make_fake_motion("flat_clip"),
        "scene_clip": _make_fake_motion("scene_clip", terrain=object()),
    }
    monkeypatch.setattr(
        batch_runtime,
        "_load_batch_motion",
        lambda entry_dict, *args, **kwargs: motions[entry_dict["stem"]],
    )
    monkeypatch.setattr(
        routing_mod,
        "default_backend_for_motion",
        lambda has_scene: "interaction_mesh" if has_scene else "frax",
    )

    seen_calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        batch_runtime,
        "_retarget_single",
        lambda model, robot, motion, ref, backend, *args, **kwargs: (
            seen_calls.append((str(backend), dict(kwargs))),
            _make_fake_retargeted(),
        )[1],
    )

    entries = [
        {
            "dataset": "amass",
            "folder_label": "amass",
            "sequence_id": "clip.npz",
            "source_path": str(harness["clip_path"]),
            "stem": stem,
        }
        for stem in ("flat_clip", "scene_clip")
    ]
    out_dir = tmp_path / "seq_out"
    out_dir.mkdir()
    failures: list[dict[str, Any]] = []

    def _run_seq(run_entries: list[dict[str, Any]], backend: str | None, **extra: Any) -> None:
        batch_runtime._run_batch_entries_sequential(
            run_entries,
            model,
            "g1_29dof",
            "smpl",
            backend,
            24,
            1.7,
            None,
            None,
            None,
            "csv",
            True,
            out_dir,
            state,
            job=Job(id="seq-job", kind="batch", request={}),
            job_id="seq-job",
            out_name="out",
            written=[],
            errors=[],
            failures=failures,
            failure_log=None,
            batch_t0=0.0,
            **extra,
        )

    _run_seq(entries, None, frax_contact_mode="off")
    assert failures == []
    assert [backend for backend, _ in seen_calls] == ["frax", "interaction_mesh"]
    assert seen_calls[0][1]["frax_contact_mode"] == "off"
    assert "frax_contact_mode" not in seen_calls[1][1]

    # Omitting frax_contact_mode preserves compatibility with legacy _retarget_single callers.
    legacy_seen: list[str] = []
    monkeypatch.setattr(
        batch_runtime,
        "_retarget_single",
        _make_legacy_retarget_single(legacy_seen),
    )
    _run_seq([entries[0]], "frax")
    assert legacy_seen == ["frax"]


def test_h2r_batch_omits_none_contact_mode_for_legacy_fake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    ran: list[str] = []

    def _legacy_seq(
        entries,
        model,
        robot_name,
        reference,
        backend,
        ik_iters,
        human_height,
        limit_frames,
        retarget_fps,
        export_fps,
        fmt,
        csv_header,
        out_dir,
        state,
        *,
        job,
        job_id,
        out_name,
        written,
        errors,
        failures,
        failure_log,
        batch_t0,
        foot_clamp_anti_penetration=False,
        t_start=None,
        t_end=None,
        done_offset=0,
        total_override=None,
        solver_log=None,
        frax_profile=None,
        use_refined_object_poses=False,
        hand_retarget_mode=None,
        window_repair=False,
    ):
        del (
            entries,
            model,
            robot_name,
            reference,
            ik_iters,
            human_height,
            limit_frames,
            retarget_fps,
            export_fps,
            fmt,
            csv_header,
            out_dir,
            state,
            job,
            job_id,
            out_name,
            errors,
            failures,
            batch_t0,
            foot_clamp_anti_penetration,
            t_start,
            t_end,
            done_offset,
            total_override,
            frax_profile,
            use_refined_object_poses,
            hand_retarget_mode,
            window_repair,
        )
        ran.append(str(backend))
        written.append("clip.csv")
        if solver_log is not None:
            solver_log.append(
                {"stem": "clip", "backend": "frax", "has_scene": False, "gpu_parallel": False}
            )
        return failure_log

    monkeypatch.setattr(batch_routes, "_run_batch_entries_sequential", _legacy_seq)

    entry = {
        "dataset": "amass",
        "folder_label": "amass",
        "sequence_id": "clip.npz",
        "source_path": str(harness["clip_path"]),
        "stem": "clip",
    }
    resp = harness["client"].post(
        "/api/batch/retarget",
        json={
            "robot": "g1_29dof",
            "backend": "frax",
            "frax_contact_mode": None,
            "entries": [entry],
        },
    )
    assert resp.status_code == 200
    job = harness["jobs"].get(resp.json()["job_id"])
    assert job is not None
    assert job.status == "done"
    assert "frax_contact_mode" not in job.request
    assert ran == ["frax"]


def test_r2r_retarget_forwards_validates_and_respects_legacy_fake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    r2r_calls: list[dict[str, Any]] = []

    def _fake_r2r(*args, **kwargs):
        del args
        r2r_calls.append(dict(kwargs))
        return _make_fake_retargeted()

    monkeypatch.setattr(r2r_mod, "retarget_robot_to_robot", _fake_r2r)

    for bad_payload in (
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "source_token": "tok-r2r",
            "backend": "newton",
            "frax_contact_mode": "support",
        },
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "source_token": "tok-r2r",
            "backend": "frax",
            "frax_profile": "legacy",
            "frax_contact_mode": "hierarchical",
        },
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "source_token": "tok-r2r",
            "backend": "frax",
            "frax_contact_mode": "",
        },
    ):
        resp = harness["client"].post("/api/r2r/retarget", json=bad_payload)
        assert resp.status_code == 422

    monkeypatch.setattr(r2r_routes, "default_backend_for_motion", lambda has_scene: "newton")
    resp = harness["client"].post(
        "/api/r2r/retarget",
        json={
            "target": "tgt_bot",
            "source": "src_bot",
            "source_token": "tok-r2r",
            "frax_contact_mode": "support",
        },
    )
    assert resp.status_code == 422
    assert r2r_calls == []

    resp = harness["client"].post(
        "/api/r2r/retarget",
        json={
            "target": "tgt_bot",
            "source": "src_bot",
            "source_token": "tok-r2r",
            "backend": "frax",
            "frax_contact_mode": "  Hierarchical ",
        },
    )
    assert resp.status_code == 200
    job = harness["jobs"].get(resp.json()["job_id"])
    assert job is not None
    assert job.status == "done"
    assert job.request["frax_contact_mode"] == "hierarchical"
    assert job.result is not None
    assert job.result["frax_contact_mode"] == "hierarchical"
    assert r2r_calls[-1]["frax_contact_mode"] == "hierarchical"

    # Legacy fake without frax_contact_mode parameter works when field is omitted/None.
    legacy_calls: list[str] = []
    monkeypatch.setattr(r2r_mod, "retarget_robot_to_robot", _make_legacy_r2r(legacy_calls))
    resp = harness["client"].post(
        "/api/r2r/retarget",
        json={
            "target": "tgt_bot",
            "source": "src_bot",
            "source_token": "tok-r2r",
            "backend": "frax",
            "frax_contact_mode": None,
        },
    )
    assert resp.status_code == 200
    legacy_job = harness["jobs"].get(resp.json()["job_id"])
    assert legacy_job is not None
    assert legacy_job.status == "done"
    assert "frax_contact_mode" not in legacy_job.request
    assert legacy_job.result is not None
    assert "frax_contact_mode" not in legacy_job.result
    assert legacy_calls == ["frax"]


def test_r2r_batch_retarget_normalizes_and_validates_frax_contact_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    r2r_calls: list[dict[str, Any]] = []

    def _fake_r2r(*args, **kwargs):
        del args
        r2r_calls.append(dict(kwargs))
        return _make_fake_retargeted()

    monkeypatch.setattr(r2r_mod, "retarget_robot_to_robot", _fake_r2r)

    entry = {"source_path": str(harness["clip_path"]), "stem": "r2r_clip"}

    for bad_payload in (
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "backend": "newton",
            "frax_contact_mode": "support",
            "entries": [entry],
        },
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "backend": "frax",
            "frax_profile": "legacy",
            "frax_contact_mode": "support",
            "entries": [entry],
        },
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "backend": "frax",
            "frax_contact_mode": "",
            "entries": [entry],
        },
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "backend": "frax",
            "frax_contact_mode": 42,
            "entries": [entry],
        },
    ):
        resp = harness["client"].post("/api/r2r/batch/retarget", json=bad_payload)
        assert resp.status_code == 422

    monkeypatch.setattr(r2r_routes, "default_ik_backend", lambda: "newton")
    resp = harness["client"].post(
        "/api/r2r/batch/retarget",
        json={
            "target": "tgt_bot",
            "source": "src_bot",
            "frax_contact_mode": "support",
            "entries": [entry],
        },
    )
    assert resp.status_code == 422
    assert r2r_calls == []

    for extra, expected_mode in (
        ({"frax_contact_mode": "  SUPPORT "}, "support"),
        ({"frax_profile": "legacy", "frax_contact_mode": "off"}, "off"),
        ({"frax_contact_mode": "hierarchical"}, "hierarchical"),
    ):
        resp = harness["client"].post(
            "/api/r2r/batch/retarget",
            json={
                "target": "tgt_bot",
                "source": "src_bot",
                "backend": "frax",
                "entries": [entry],
                **extra,
            },
        )
        assert resp.status_code == 200
        job = harness["jobs"].get(resp.json()["job_id"])
        assert job is not None
        assert job.status == "done"
        assert job.result is not None
        assert job.result["failures"] == []
        assert job.result["written"] == ["clip.csv"]
        assert job.request["frax_contact_mode"] == expected_mode
        assert r2r_calls[-1]["frax_contact_mode"] == expected_mode
        if "frax_profile" in extra:
            assert job.request["frax_profile"] == extra["frax_profile"]
            assert r2r_calls[-1]["frax_profile"] == extra["frax_profile"]

    # Omitted and explicit None omit the kwarg through both batch worker and helper.
    legacy_calls: list[str] = []
    monkeypatch.setattr(r2r_mod, "retarget_robot_to_robot", _make_legacy_r2r(legacy_calls))
    for payload in (
        {"target": "tgt_bot", "source": "src_bot", "backend": "frax", "entries": [entry]},
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "backend": "frax",
            "frax_contact_mode": None,
            "entries": [entry],
        },
    ):
        resp = harness["client"].post("/api/r2r/batch/retarget", json=payload)
        assert resp.status_code == 200
        job = harness["jobs"].get(resp.json()["job_id"])
        assert job is not None
        assert job.status == "done"
        assert "frax_contact_mode" not in job.request
    assert legacy_calls == ["frax", "frax"]


def test_r2r_batch_worker_validation_replay_and_direct_helper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    state = harness["state"]
    entry = {"source_path": str(harness["clip_path"]), "stem": "r2r_clip"}
    r2r_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        r2r_mod,
        "retarget_robot_to_robot",
        lambda *args, **kwargs: (r2r_calls.append(dict(kwargs)), _make_fake_retargeted())[1],
    )

    # Worker guards reject invalid/incompatible payloads even outside the route.
    for idx, bad_body in enumerate(
        (
            {
                "target": "tgt_bot",
                "source": "src_bot",
                "backend": "newton",
                "frax_contact_mode": "support",
                "entries": [entry],
            },
            {
                "target": "tgt_bot",
                "source": "src_bot",
                "backend": "frax",
                "frax_profile": "legacy",
                "frax_contact_mode": "support",
                "entries": [entry],
            },
            {
                "target": "tgt_bot",
                "source": "src_bot",
                "backend": "frax",
                "frax_contact_mode": "",
                "entries": [entry],
            },
        )
    ):
        bad_job = Job(id=f"r2r-bad-{idx}", kind="r2r_batch", request={})
        r2r_runtime._run_r2r_batch_job(bad_job, bad_body, state)
        assert bad_job.status == "error"
    assert r2r_calls == []

    # Direct worker run records canonical mode for JobSpec replay and replays cleanly.
    job = Job(id="r2r-direct", kind="r2r_batch", request={})
    r2r_runtime._run_r2r_batch_job(
        job,
        {
            "target": "tgt_bot",
            "source": "src_bot",
            "backend": "frax",
            "frax_contact_mode": "  OFF ",
            "entries": [entry],
        },
        state,
    )
    assert job.status == "done"
    assert job.request["frax_contact_mode"] == "off"
    assert r2r_calls[-1]["frax_contact_mode"] == "off"

    spec = normalize_job_spec(build_job_spec("r2r_batch", job.request))
    assert spec["request"]["frax_contact_mode"] == "off"
    replay_job = Job(id="r2r-replay", kind="r2r_batch", request={})
    r2r_runtime._run_r2r_batch_job(replay_job, spec["request"], state)
    assert replay_job.status == "done"
    assert replay_job.request["frax_contact_mode"] == "off"
    assert r2r_calls[-1]["frax_contact_mode"] == "off"

    # Stale frax_contact_mode in job.request is dropped when body omits it.
    stale_job = Job(id="r2r-stale", kind="r2r_batch", request={"frax_contact_mode": "support"})
    r2r_runtime._run_r2r_batch_job(
        stale_job,
        {"target": "tgt_bot", "source": "src_bot", "backend": "frax", "entries": [entry]},
        state,
    )
    assert stale_job.status == "done"
    assert "frax_contact_mode" not in stale_job.request
    assert "frax_contact_mode" not in r2r_calls[-1]

    # Direct _r2r_retarget_from_path validates and forwards / omits frax_contact_mode.
    src = state.robots["src_bot"]
    tgt = state.robots["tgt_bot"]
    r2r_runtime._r2r_retarget_from_path(
        src,
        tgt,
        harness["clip_path"],
        calibrated_joint_q={"j0": 0.0},
        retarget_fps=None,
        ik_iters=24,
        backend="frax",
        frax_contact_mode="hierarchical",
    )
    assert r2r_calls[-1]["frax_contact_mode"] == "hierarchical"

    for bad_kwargs in (
        {"backend": "newton", "frax_contact_mode": "off"},
        {"backend": "frax", "frax_profile": "legacy", "frax_contact_mode": "support"},
        {"backend": "frax", "frax_contact_mode": "bad"},
    ):
        with pytest.raises(ValueError):
            r2r_runtime._r2r_retarget_from_path(
                src,
                tgt,
                harness["clip_path"],
                calibrated_joint_q={"j0": 0.0},
                retarget_fps=None,
                ik_iters=24,
                **bad_kwargs,
            )


def test_cli_reproduction_includes_frax_contact_mode_for_flat_and_scene(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = _build_harness(tmp_path, monkeypatch)
    frax_configs: list[Any] = []
    monkeypatch.setattr(
        frax_backend_mod,
        "FraxPipeline",
        _make_fake_frax_pipeline(frax_configs),
        raising=False,
    )

    # End-to-end via /api/retarget -> real worker -> terminal FraxPipeline -> /api/job/{id}/cli.
    resp = harness["client"].post(
        "/api/retarget",
        json={
            "robot": "g1_29dof",
            "motion_token": "tok-h2r",
            "backend": "frax",
            "frax_contact_mode": "off",
        },
    )
    assert resp.status_code == 200
    assert frax_configs[-1].contact_mode == "off"
    cli_resp = harness["client"].get(f"/api/job/{resp.json()['job_id']}/cli")
    assert cli_resp.status_code == 200
    cli_body = cli_resp.json()
    assert cli_body["available"] is True
    tokens = shlex.split(cli_body["command"])
    assert tokens[:3] == ["hhtools", "retarget", "run"]
    assert tokens[tokens.index("--frax-contact-mode") + 1] == "off"

    jobs = harness["jobs"]
    clip = str(harness["clip_path"])

    # Flat retarget and batch commands emit --frax-contact-mode when set and omit when absent.
    for kind, base_req in (
        ("retarget", {"robot": "g1_29dof", "backend": "frax", "source_path": clip}),
        (
            "batch",
            {
                "robot": "g1_29dof",
                "backend": "frax",
                "entries": [{"source_path": clip, "has_scene": False}],
            },
        ),
    ):
        for mode in ("off", "support", "hierarchical"):
            out = jobs.cli_reproduction(kind, {**base_req, "frax_contact_mode": mode})
            assert out["available"] is True
            cmd = shlex.split(out["command"])
            assert cmd[:3] == ["hhtools", "retarget", "run"]
            assert cmd[cmd.index("--frax-contact-mode") + 1] == mode
        omitted = jobs.cli_reproduction(kind, base_req)
        assert omitted["available"] is True
        assert "--frax-contact-mode" not in shlex.split(omitted["command"])

    # Scene retarget/batch commands emit --frax-contact-mode for off/support; reject hierarchical.
    for kind, base_req in (
        (
            "retarget",
            {"robot": "g1_29dof", "backend": "frax", "has_scene": True, "source_path": clip},
        ),
        (
            "batch",
            {
                "robot": "g1_29dof",
                "backend": "frax",
                "entries": [{"source_path": clip, "has_scene": True}],
            },
        ),
    ):
        for mode in ("off", "support"):
            out = jobs.cli_reproduction(kind, {**base_req, "frax_contact_mode": mode})
            assert out["available"] is True
            cmd = shlex.split(out["command"])
            assert cmd[:4] == ["hhtools", "retarget", "interaction-mesh", "run"]
            assert cmd[cmd.index("--solver") + 1] == "frax"
            assert cmd[cmd.index("--frax-contact-mode") + 1] == mode
        omitted = jobs.cli_reproduction(kind, base_req)
        assert omitted["available"] is True
        assert "--frax-contact-mode" not in shlex.split(omitted["command"])
        hier = jobs.cli_reproduction(kind, {**base_req, "frax_contact_mode": "hierarchical"})
        assert hier["available"] is False

    # Legacy + off is valid; non-FRAX, legacy + enabled, and invalid modes are rejected.
    legacy_off = jobs.cli_reproduction(
        "retarget",
        {
            "robot": "g1_29dof",
            "backend": "frax",
            "source_path": clip,
            "frax_profile": "legacy",
            "frax_contact_mode": "off",
        },
    )
    assert legacy_off["available"] is True
    legacy_cmd = shlex.split(legacy_off["command"])
    assert legacy_cmd[legacy_cmd.index("--frax-profile") + 1] == "legacy"
    assert legacy_cmd[legacy_cmd.index("--frax-contact-mode") + 1] == "off"

    for invalid_req in (
        {
            "robot": "g1_29dof",
            "backend": "newton",
            "source_path": clip,
            "frax_contact_mode": "off",
        },
        {
            "robot": "g1_29dof",
            "backend": "interaction_mesh",
            "source_path": clip,
            "frax_contact_mode": "off",
        },
        {
            "robot": "g1_29dof",
            "backend": "frax",
            "source_path": clip,
            "frax_profile": "legacy",
            "frax_contact_mode": "support",
        },
        {
            "robot": "g1_29dof",
            "backend": "frax",
            "has_scene": True,
            "source_path": clip,
            "frax_profile": "legacy",
            "frax_contact_mode": "support",
        },
        {"robot": "g1_29dof", "backend": "frax", "source_path": clip, "frax_contact_mode": "bad"},
        {"robot": "g1_29dof", "backend": "frax", "source_path": clip, "frax_contact_mode": ""},
    ):
        assert jobs.cli_reproduction("retarget", invalid_req)["available"] is False
