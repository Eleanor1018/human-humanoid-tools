"""Tests for EMR frax_profile, frax_contact_mode, and refined object poses across Agent wiring."""

from __future__ import annotations

import sys
import threading
import types
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from hhtools.agent.h2r_job_executor import (
    H2RExecutorBindings,
    H2RJobExecutor,
    H2RPreview,
    ResolvedMotion,
)
from hhtools.agent.r2r_job_executor import (
    PreparedR2RSource,
    R2RExecutorBindings,
    R2RJobExecutor,
    R2RPreview,
    ResolvedR2RTrajectory,
)
from hhtools.contracts import (
    AgentH2RExecutionParameters,
    AgentR2RExecutionParameters,
    AssetCategory,
    AssetInspection,
    AssetKind,
    BackendCapability,
    InspectionStatus,
    JobSpecCalibration,
    JobSpecInput,
    JobSpecKind,
    JobSpecProvenance,
    JobSpecRobot,
    JobSpecV2,
    OutputPolicy,
    RetargetPreflightRequest,
)
from hhtools.services.artifacts import ArtifactStore
from hhtools.services.capabilities import CapabilitiesService
from hhtools.services.jobs import JobExecutionContext, JobExecutionError
from hhtools.services.legacy_job_upgrade import LegacyJobUpgradeError
from hhtools.services.legacy_job_upgrade import _parameters as upgrade_parameters
from hhtools.services.preflight import _normalize_parameters as normalize_h2r_parameters
from hhtools.services.preflight import _PreflightFailureError
from hhtools.services.r2r_preflight import _normalize_parameters as normalize_r2r_parameters

SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
SHA_D = "d" * 64


def _backend(backend_id: str) -> BackendCapability:
    return BackendCapability(
        backend_id=backend_id,
        display_name=backend_id.upper(),
        available=True,
        supported_categories=[AssetCategory.PLAIN_MOTION, AssetCategory.OBJECT_INTERACTION],
        output_formats=["csv", "pkl"],
        features={},
        limits={"max_ik_iterations": 200, "max_retarget_fps": 1000.0, "max_human_height": 10.0},
    )


def _inspection(frame_count: int = 120, frame_rate_hz: float = 30.0) -> AssetInspection:
    return AssetInspection(
        asset_id=f"asset:sha256:{SHA_A}",
        kind=AssetKind.MOTION_BUNDLE,
        status=InspectionStatus.VALID,
        category=AssetCategory.OBJECT_INTERACTION,
        frame_count=frame_count,
        frame_rate_hz=frame_rate_hz,
    )


def test_execution_parameter_contracts_validate_emr_options() -> None:
    ok_h2r = AgentH2RExecutionParameters.model_validate(
        {
            "backend": "frax",
            "run_mode": "smoke",
            "limit_frames": 30,
            "human_height": 1.7,
            "foot_clamp_anti_penetration": False,
            "reference": "smpl",
            "retarget_profile": "user_overlay",
            "output_format": "csv",
            "frax_profile": "emr",
            "use_refined_object_poses": True,
        }
    )
    assert ok_h2r.frax_profile == "emr"
    assert ok_h2r.use_refined_object_poses is True

    with pytest.raises(ValidationError):
        AgentH2RExecutionParameters.model_validate(
            {
                "backend": "newton",
                "run_mode": "smoke",
                "limit_frames": 30,
                "human_height": 1.7,
                "foot_clamp_anti_penetration": False,
                "reference": "smpl",
                "retarget_profile": "user_overlay",
                "output_format": "csv",
                "frax_profile": "emr",
            }
        )

    with pytest.raises(ValidationError):
        AgentH2RExecutionParameters.model_validate(
            {
                "backend": "interaction_mesh",
                "run_mode": "smoke",
                "limit_frames": 30,
                "human_height": 1.7,
                "foot_clamp_anti_penetration": False,
                "reference": "smpl",
                "retarget_profile": "user_overlay",
                "output_format": "csv",
                "use_refined_object_poses": True,
            }
        )

    ok_r2r = AgentR2RExecutionParameters.model_validate(
        {
            "backend": "frax",
            "run_mode": "smoke",
            "limit_frames": 30,
            "trajectory_profile": "mimic",
            "output_format": "csv",
            "frax_profile": "emr",
        }
    )
    assert ok_r2r.frax_profile == "emr"

    with pytest.raises(ValidationError):
        AgentR2RExecutionParameters.model_validate(
            {
                "backend": "newton",
                "run_mode": "smoke",
                "limit_frames": 30,
                "trajectory_profile": "mimic",
                "output_format": "csv",
                "frax_profile": "legacy",
            }
        )


def test_h2r_preflight_normalizes_and_validates_emr_parameters() -> None:
    insp = _inspection()
    frax = _backend("frax")
    newton = _backend("newton")

    req_default = RetargetPreflightRequest(
        motion_asset_id=f"asset:sha256:{SHA_A}",
        robot_id="rp1",
        backend="frax",
        parameters={"run_mode": "smoke", "limit_frames": 30},
    )
    norm_default = normalize_h2r_parameters(
        req_default,
        insp,
        backend=frax,
        reference="smpl",
        profile_source="user_overlay",
        default_human_height=1.7,
    )
    assert "frax_profile" not in norm_default
    assert "use_refined_object_poses" not in norm_default

    req_emr = RetargetPreflightRequest(
        motion_asset_id=f"asset:sha256:{SHA_A}",
        robot_id="rp1",
        backend="frax",
        parameters={
            "run_mode": "smoke",
            "limit_frames": 30,
            "frax_profile": "EMR",
            "use_refined_object_poses": True,
        },
    )
    norm_emr = normalize_h2r_parameters(
        req_emr,
        insp,
        backend=frax,
        reference="smpl",
        profile_source="user_overlay",
        default_human_height=1.7,
    )
    assert norm_emr["frax_profile"] == "emr"
    assert norm_emr["use_refined_object_poses"] is True

    with pytest.raises(_PreflightFailureError) as exc_backend:
        normalize_h2r_parameters(
            RetargetPreflightRequest(
                motion_asset_id=f"asset:sha256:{SHA_A}",
                robot_id="rp1",
                backend="newton",
                parameters={"frax_profile": "emr"},
            ),
            insp,
            backend=newton,
            reference="smpl",
            profile_source="user_overlay",
            default_human_height=1.7,
        )
    assert exc_backend.value.error.code == "INVALID_PARAMETER"

    with pytest.raises(_PreflightFailureError) as exc_refined:
        normalize_h2r_parameters(
            RetargetPreflightRequest(
                motion_asset_id=f"asset:sha256:{SHA_A}",
                robot_id="rp1",
                backend="newton",
                parameters={"use_refined_object_poses": True},
            ),
            insp,
            backend=newton,
            reference="smpl",
            profile_source="user_overlay",
            default_human_height=1.7,
        )
    assert exc_refined.value.error.code == "INVALID_PARAMETER"

    with pytest.raises(_PreflightFailureError) as exc_bad_val:
        normalize_h2r_parameters(
            RetargetPreflightRequest(
                motion_asset_id=f"asset:sha256:{SHA_A}",
                robot_id="rp1",
                backend="frax",
                parameters={"frax_profile": "unknown"},
            ),
            insp,
            backend=frax,
            reference="smpl",
            profile_source="user_overlay",
            default_human_height=1.7,
        )
    assert exc_bad_val.value.error.code == "INVALID_PARAMETER"


def test_r2r_preflight_normalizes_and_validates_frax_profile() -> None:
    insp = _inspection()
    limits = {"max_ik_iterations": 200, "max_retarget_fps": 1000.0}

    norm_default = normalize_r2r_parameters(
        SimpleNamespace(parameters={"run_mode": "smoke", "limit_frames": 20}),  # type: ignore[arg-type]
        insp,
        backend_id="frax",
        backend_limits=limits,
    )
    assert "frax_profile" not in norm_default

    norm_emr = normalize_r2r_parameters(
        SimpleNamespace(
            parameters={"run_mode": "smoke", "limit_frames": 20, "frax_profile": "EMR"}
        ),  # type: ignore[arg-type]
        insp,
        backend_id="frax",
        backend_limits=limits,
    )
    assert norm_emr["frax_profile"] == "emr"

    with pytest.raises(_PreflightFailureError):
        normalize_r2r_parameters(
            SimpleNamespace(parameters={"run_mode": "smoke", "frax_profile": "emr"}),  # type: ignore[arg-type]
            insp,
            backend_id="newton",
            backend_limits=limits,
        )


def test_capabilities_advertises_emr_profile_and_object_feedback() -> None:
    response = CapabilitiesService(robot_provider=lambda: []).get_capabilities()
    frax = next(b for b in response.backends if b.backend_id == "frax")
    assert frax.features["emr_profile"] is True
    assert frax.features["object_feedback"] is True


def test_legacy_job_upgrade_preserves_emr_parameters_on_frax() -> None:
    params = upgrade_parameters(
        {
            "limit_frames": 30,
            "frax_profile": "EMR",
            "use_refined_object_poses": True,
        },
        "frax",
    )
    assert params["frax_profile"] == "emr"
    assert params["use_refined_object_poses"] is True

    with pytest.raises(LegacyJobUpgradeError):
        upgrade_parameters({"frax_profile": "emr"}, "newton")

    with pytest.raises(LegacyJobUpgradeError):
        upgrade_parameters({"use_refined_object_poses": True}, "interaction_mesh")


@dataclass
class _StubMotion:
    framerate: float = 30.0
    terrain: Any = None
    objects: tuple[Any, ...] = ()
    hierarchy: Any = None


@dataclass
class _StubRetargeted:
    num_frames: int = 4
    sample_rate: float = 30.0
    meta: dict[str, Any] | None = None


def test_h2r_executor_forwards_frax_profile_and_refined_object_poses(tmp_path: Path) -> None:
    source_path = tmp_path / "clip.npz"
    source_path.write_bytes(b"npz")
    captured: dict[str, Any] = {}

    def _run_retarget(*args, **kwargs):
        captured["retarget_kwargs"] = kwargs
        return _StubRetargeted()

    def _build_preview(*args, **kwargs):
        captured["preview_kwargs"] = kwargs
        return H2RPreview(document={"ok": True}, diagnostics={"available": False})

    def _write_export(*args, **kwargs):
        captured["export_kwargs"] = kwargs
        out = args[3] / "clip.csv"
        out.write_text("0\n", encoding="utf-8")
        return out

    executor = H2RJobExecutor(
        H2RExecutorBindings(
            validate_spec=lambda spec: None,
            resolve_motion=lambda asset_id: ResolvedMotion(
                asset_id=asset_id,
                category=AssetCategory.OBJECT_INTERACTION,
                dataset="omomo",
                source_path=source_path,
                stem="clip",
            ),
            load_motion=lambda resolved: _StubMotion(),
            ground_motion=lambda motion: motion,
            prepare_motion=lambda motion, fps: (motion, 30.0),
            get_robot_model=lambda spec: object(),
            run_retarget=_run_retarget,
            build_preview=_build_preview,
            write_export=_write_export,
        ),
        temporary_root=tmp_path / "tmp",
    )
    spec = JobSpecV2(
        kind=JobSpecKind.RETARGET,
        plan_id=f"plan:sha256:{SHA_D}",
        inputs=[JobSpecInput(asset_id=f"asset:sha256:{SHA_A}", sha256=SHA_A)],
        robot=JobSpecRobot(robot_id="rp1", asset_id=f"asset:sha256:{SHA_B}", config_sha256=SHA_B),
        backend="frax",
        effective_parameters={
            "run_mode": "smoke",
            "limit_frames": 4,
            "human_height": 1.7,
            "foot_clamp_anti_penetration": False,
            "reference": "smpl",
            "retarget_profile": "user_overlay",
            "output_format": "csv",
            "frax_profile": "emr",
            "use_refined_object_poses": True,
        },
        output_policy=OutputPolicy.CREATE_NEW,
        provenance=JobSpecProvenance(hhtools_git_commit="test", hhtools_dirty=False, python="3.13"),
        created_at=datetime(2026, 12, 8, tzinfo=UTC),
    )
    store = ArtifactStore(tmp_path / "artifacts")
    context = JobExecutionContext(
        job_id="job:h2r-emr",
        spec=spec,
        artifact_store=store,
        cancellation_event=threading.Event(),
        progress_callback=lambda item, delay: None,
    )
    result = executor(spec, context)
    assert captured["retarget_kwargs"]["frax_profile"] == "emr"
    assert captured["preview_kwargs"]["use_refined_object_poses"] is True
    assert captured["export_kwargs"]["use_refined_object_poses"] is True
    assert result.summary["frax_profile"] == "emr"
    assert result.summary["use_refined_object_poses"] is True


def test_r2r_executor_forwards_frax_profile(tmp_path: Path) -> None:
    source_path = tmp_path / "traj.csv"
    source_path.write_text("0\n", encoding="utf-8")
    captured: dict[str, Any] = {}

    def _run_r2r(*args, **kwargs):
        captured["r2r_kwargs"] = kwargs
        return _StubRetargeted()

    def _write_export(*args, **kwargs):
        out = args[6] / "traj.csv"
        out.write_text("0\n", encoding="utf-8")
        return out

    executor = R2RJobExecutor(
        R2RExecutorBindings(
            validate_spec=lambda spec: None,
            resolve_trajectory=lambda asset_id: ResolvedR2RTrajectory(
                asset_id=asset_id,
                source_robot_id="src_bot",
                source_path=source_path,
                stem="traj",
                profile="mimic",
                has_scene=False,
            ),
            get_source_model=lambda spec: object(),
            get_target_model=lambda spec: object(),
            prepare_source=lambda resolved, model, **kwargs: PreparedR2RSource(
                motion=_StubMotion(),
                playback=object(),
                source_fps=30.0,
                num_frames=4,
                source_path=source_path,
                stem="traj",
            ),
            load_pair_calibration=lambda s, t: {"hip": 0.0},
            prepare_motion=lambda motion, fps: (motion, 30.0),
            run_r2r=_run_r2r,
            build_preview=lambda *args: R2RPreview(
                document={"ok": True}, diagnostics={"available": False}
            ),
            write_export=_write_export,
        ),
        temporary_root=tmp_path / "tmp",
    )
    spec = JobSpecV2(
        kind=JobSpecKind.R2R_RETARGET,
        plan_id=f"plan:sha256:{SHA_D}",
        inputs=[JobSpecInput(asset_id=f"asset:sha256:{SHA_A}", sha256=SHA_A)],
        source_robot=JobSpecRobot(
            robot_id="src_bot", asset_id=f"asset:sha256:{SHA_B}", config_sha256=SHA_B
        ),
        robot=JobSpecRobot(
            robot_id="tgt_bot", asset_id=f"asset:sha256:{SHA_C}", config_sha256=SHA_C
        ),
        calibration=JobSpecCalibration(calibration_id=f"cal:sha256:{SHA_D}", sha256=SHA_D),
        backend="frax",
        effective_parameters={
            "run_mode": "smoke",
            "limit_frames": 4,
            "source_fps": 30.0,
            "retarget_fps": None,
            "trajectory_profile": "mimic",
            "output_format": "csv",
            "frax_profile": "emr",
        },
        output_policy=OutputPolicy.CREATE_NEW,
        provenance=JobSpecProvenance(hhtools_git_commit="test", hhtools_dirty=False, python="3.13"),
        created_at=datetime(2026, 12, 8, tzinfo=UTC),
    )
    store = ArtifactStore(tmp_path / "artifacts")
    context = JobExecutionContext(
        job_id="job:r2r-emr",
        spec=spec,
        artifact_store=store,
        cancellation_event=threading.Event(),
        progress_callback=lambda item, delay: None,
    )
    result = executor(spec, context)
    assert captured["r2r_kwargs"]["frax_profile"] == "emr"
    assert result.summary["frax_profile"] == "emr"


@dataclass
class _StubPipelineConfig:
    clip_floor_snap_robust: bool = False


def _make_h2r_spec(*, backend: str = "frax", **extra_parameters: Any) -> JobSpecV2:
    return JobSpecV2(
        kind=JobSpecKind.RETARGET,
        plan_id=f"plan:sha256:{SHA_D}",
        inputs=[JobSpecInput(asset_id=f"asset:sha256:{SHA_A}", sha256=SHA_A)],
        robot=JobSpecRobot(robot_id="rp1", asset_id=f"asset:sha256:{SHA_B}", config_sha256=SHA_B),
        backend=backend,
        effective_parameters={
            "run_mode": "smoke",
            "limit_frames": 4,
            "human_height": 1.7,
            "foot_clamp_anti_penetration": False,
            "reference": "smpl",
            "retarget_profile": "user_overlay",
            "output_format": "csv",
            **extra_parameters,
        },
        output_policy=OutputPolicy.CREATE_NEW,
        provenance=JobSpecProvenance(hhtools_git_commit="test", hhtools_dirty=False, python="3.13"),
        created_at=datetime(2026, 12, 12, tzinfo=UTC),
    )


def _make_r2r_spec(*, backend: str = "frax", **extra_parameters: Any) -> JobSpecV2:
    return JobSpecV2(
        kind=JobSpecKind.R2R_RETARGET,
        plan_id=f"plan:sha256:{SHA_D}",
        inputs=[JobSpecInput(asset_id=f"asset:sha256:{SHA_A}", sha256=SHA_A)],
        source_robot=JobSpecRobot(
            robot_id="src_bot", asset_id=f"asset:sha256:{SHA_B}", config_sha256=SHA_B
        ),
        robot=JobSpecRobot(
            robot_id="tgt_bot", asset_id=f"asset:sha256:{SHA_C}", config_sha256=SHA_C
        ),
        calibration=JobSpecCalibration(calibration_id=f"cal:sha256:{SHA_D}", sha256=SHA_D),
        backend=backend,
        effective_parameters={
            "run_mode": "smoke",
            "limit_frames": 4,
            "source_fps": 30.0,
            "retarget_fps": None,
            "trajectory_profile": "mimic",
            "output_format": "csv",
            **extra_parameters,
        },
        output_policy=OutputPolicy.CREATE_NEW,
        provenance=JobSpecProvenance(hhtools_git_commit="test", hhtools_dirty=False, python="3.13"),
        created_at=datetime(2026, 12, 12, tzinfo=UTC),
    )


def _make_h2r_executor(
    tmp_path: Path,
    *,
    category: AssetCategory = AssetCategory.PLAIN_MOTION,
    motion: _StubMotion | None = None,
    retargeted: _StubRetargeted | None = None,
    captured: dict[str, Any],
) -> H2RJobExecutor:
    tmp_path.mkdir(parents=True, exist_ok=True)
    source_path = tmp_path / "clip.npz"
    source_path.write_bytes(b"npz")
    stub_motion = motion if motion is not None else _StubMotion()
    stub_result = retargeted if retargeted is not None else _StubRetargeted()

    def _run_retarget(*args: Any, **kwargs: Any) -> _StubRetargeted:
        captured["retarget_kwargs"] = kwargs
        return stub_result

    def _build_preview(*args: Any, **kwargs: Any) -> H2RPreview:
        captured["preview_kwargs"] = kwargs
        return H2RPreview(document={"ok": True}, diagnostics={"available": False})

    def _write_export(*args: Any, **kwargs: Any) -> Path:
        captured["export_kwargs"] = kwargs
        out = args[3] / "clip.csv"
        out.write_text("0\n", encoding="utf-8")
        return out

    return H2RJobExecutor(
        H2RExecutorBindings(
            validate_spec=lambda spec: None,
            resolve_motion=lambda asset_id: ResolvedMotion(
                asset_id=asset_id,
                category=category,
                dataset="lafan",
                source_path=source_path,
                stem="clip",
            ),
            load_motion=lambda resolved: stub_motion,
            ground_motion=lambda m: m,
            prepare_motion=lambda m, fps: (m, 30.0),
            get_robot_model=lambda spec: object(),
            run_retarget=_run_retarget,
            build_preview=_build_preview,
            write_export=_write_export,
        ),
        temporary_root=tmp_path / "tmp",
    )


def _make_r2r_executor(
    tmp_path: Path,
    *,
    retargeted: _StubRetargeted | None = None,
    captured: dict[str, Any],
) -> R2RJobExecutor:
    tmp_path.mkdir(parents=True, exist_ok=True)
    source_path = tmp_path / "traj.csv"
    source_path.write_text("0\n", encoding="utf-8")
    stub_result = retargeted if retargeted is not None else _StubRetargeted()

    def _run_r2r(*args: Any, **kwargs: Any) -> _StubRetargeted:
        captured["r2r_kwargs"] = kwargs
        return stub_result

    def _write_export(*args: Any, **kwargs: Any) -> Path:
        out = args[6] / "traj.csv"
        out.write_text("0\n", encoding="utf-8")
        return out

    return R2RJobExecutor(
        R2RExecutorBindings(
            validate_spec=lambda spec: None,
            resolve_trajectory=lambda asset_id: ResolvedR2RTrajectory(
                asset_id=asset_id,
                source_robot_id="src_bot",
                source_path=source_path,
                stem="traj",
                profile="mimic",
                has_scene=False,
            ),
            get_source_model=lambda spec: object(),
            get_target_model=lambda spec: object(),
            prepare_source=lambda resolved, model, **kwargs: PreparedR2RSource(
                motion=_StubMotion(),
                playback=object(),
                source_fps=30.0,
                num_frames=4,
                source_path=source_path,
                stem="traj",
            ),
            load_pair_calibration=lambda s, t: {"hip": 0.0},
            prepare_motion=lambda m, fps: (m, 30.0),
            run_r2r=_run_r2r,
            build_preview=lambda *args: R2RPreview(
                document={"ok": True}, diagnostics={"available": False}
            ),
            write_export=_write_export,
        ),
        temporary_root=tmp_path / "tmp",
    )


def _make_job_context(tmp_path: Path, job_id: str, spec: JobSpecV2) -> JobExecutionContext:
    return JobExecutionContext(
        job_id=job_id,
        spec=spec,
        artifact_store=ArtifactStore(tmp_path / "artifacts"),
        cancellation_event=threading.Event(),
        progress_callback=lambda item, delay: None,
    )


def _install_fake_frax_backend(
    monkeypatch: pytest.MonkeyPatch,
    captured: dict[str, Any],
) -> None:
    import hhtools.retarget.frax_backend as real_frax_backend
    import hhtools.retarget.frax_backend.config as real_frax_config
    import hhtools.retarget.frax_backend.policies as real_frax_policies

    _ = real_frax_policies

    def _fake_frax_config_for_preset(preset: Any, **overrides: Any) -> SimpleNamespace:
        captured["config_overrides"] = dict(overrides)
        return SimpleNamespace(
            profile=overrides.get("profile", "emr"),
            contact_mode=overrides.get("contact_mode", "support"),
            hand_retarget_mode=overrides.get("hand_retarget_mode", "off"),
            window_repair=overrides.get("window_repair", False),
        )

    class _FakeFraxPipeline:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["flat_pipeline_kwargs"] = kwargs

        def run(self, motion: Any, **kwargs: Any) -> _StubRetargeted:
            return _StubRetargeted(meta={})

    class _FakeFraxSceneConfig:
        @classmethod
        def from_profile(cls, profile: str, **overrides: Any) -> SimpleNamespace:
            captured["scene_profile"] = profile
            return SimpleNamespace(profile=profile, **overrides)

    class _FakeFraxScenePipeline:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["scene_pipeline_kwargs"] = kwargs

        @classmethod
        def from_calibration(cls, *args: Any, **kwargs: Any) -> _FakeFraxScenePipeline:
            return cls(*args, **kwargs)

        def run(self, motion: Any, **kwargs: Any) -> _StubRetargeted:
            return _StubRetargeted(meta={})

    fake_mod = types.ModuleType("hhtools.retarget.frax_backend")
    fake_mod.__path__ = real_frax_backend.__path__  # type: ignore[attr-defined]
    fake_mod.FraxConfig = real_frax_config.FraxConfig  # type: ignore[attr-defined]
    fake_mod.frax_config_for_preset = _fake_frax_config_for_preset  # type: ignore[attr-defined]
    fake_mod.FraxPipeline = _FakeFraxPipeline  # type: ignore[attr-defined]
    fake_mod.FraxSceneConfig = _FakeFraxSceneConfig  # type: ignore[attr-defined]
    fake_mod.FraxScenePipeline = _FakeFraxScenePipeline  # type: ignore[attr-defined]
    fake_mod.default_ik_backend = lambda: "frax"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hhtools.retarget.frax_backend", fake_mod)


def test_h2r_executor_forwards_frax_contact_mode_and_reports_hierarchy_telemetry(
    tmp_path: Path,
) -> None:
    captured: dict[str, Any] = {}
    executor = _make_h2r_executor(
        tmp_path,
        category=AssetCategory.PLAIN_MOTION,
        retargeted=_StubRetargeted(
            meta={
                "frax": {
                    "profile": "emr",
                    "contact_mode": "hierarchical",
                    "qp_hierarchy_attempts": 18,
                    "qp_hierarchy_fallbacks": 2,
                }
            }
        ),
        captured=captured,
    )
    spec = _make_h2r_spec(
        backend="frax",
        frax_profile="emr",
        frax_contact_mode="hierarchical",
    )
    result = executor(spec, _make_job_context(tmp_path, "job:h2r-hier", spec))
    assert captured["retarget_kwargs"]["frax_profile"] == "emr"
    assert captured["retarget_kwargs"]["frax_contact_mode"] == "hierarchical"
    assert result.summary["frax_profile"] == "emr"
    assert result.summary["frax_contact_mode"] == "hierarchical"
    assert result.summary["qp_hierarchy_attempts"] == 18
    assert result.summary["qp_hierarchy_fallbacks"] == 2
    assert type(result.summary["qp_hierarchy_attempts"]) is int
    assert type(result.summary["qp_hierarchy_fallbacks"]) is int


def test_h2r_executor_exposes_effective_frax_meta_when_omitted_and_preserves_telemetry(
    tmp_path: Path,
) -> None:
    captured: dict[str, Any] = {}
    executor = _make_h2r_executor(
        tmp_path / "run-emr",
        category=AssetCategory.OBJECT_INTERACTION,
        retargeted=_StubRetargeted(
            meta={
                "frax": {
                    "profile": "emr",
                    "contact_mode": "support",
                    "window_repair": {"enabled": True},
                }
            }
        ),
        captured=captured,
    )
    spec = _make_h2r_spec(
        backend="frax",
        use_refined_object_poses=True,
        hand_retarget_mode="auto",
    )
    result = executor(spec, _make_job_context(tmp_path / "run-emr", "job:h2r-omitted-emr", spec))
    assert "frax_profile" not in captured["retarget_kwargs"]
    assert "frax_contact_mode" not in captured["retarget_kwargs"]
    assert result.summary["frax_profile"] == "emr"
    assert result.summary["frax_contact_mode"] == "support"
    assert result.summary["use_refined_object_poses"] is True
    assert result.summary["hand_retarget_mode"] == "auto"
    assert result.summary["window_repair"] is True
    assert "qp_hierarchy_attempts" not in result.summary
    assert "qp_hierarchy_fallbacks" not in result.summary

    captured_legacy: dict[str, Any] = {}
    executor_legacy = _make_h2r_executor(
        tmp_path / "run-legacy",
        category=AssetCategory.PLAIN_MOTION,
        retargeted=_StubRetargeted(meta={"frax": {"profile": "legacy", "contact_mode": "off"}}),
        captured=captured_legacy,
    )
    spec_legacy = _make_h2r_spec(backend="frax")
    res_legacy = executor_legacy(
        spec_legacy,
        _make_job_context(tmp_path / "run-legacy", "job:h2r-omitted-legacy", spec_legacy),
    )
    assert "frax_profile" not in captured_legacy["retarget_kwargs"]
    assert "frax_contact_mode" not in captured_legacy["retarget_kwargs"]
    assert res_legacy.summary["frax_profile"] == "legacy"
    assert res_legacy.summary["frax_contact_mode"] == "off"

    captured_newton: dict[str, Any] = {}
    executor_newton = _make_h2r_executor(
        tmp_path / "run-newton",
        category=AssetCategory.PLAIN_MOTION,
        retargeted=_StubRetargeted(meta={}),
        captured=captured_newton,
    )
    spec_newton = _make_h2r_spec(backend="newton")
    res_newton = executor_newton(
        spec_newton,
        _make_job_context(tmp_path / "run-newton", "job:h2r-newton", spec_newton),
    )
    assert "frax_profile" not in res_newton.summary
    assert "frax_contact_mode" not in res_newton.summary


def test_h2r_executor_rejects_invalid_frax_contact_mode_combinations(tmp_path: Path) -> None:
    captured: dict[str, Any] = {}
    executor = _make_h2r_executor(
        tmp_path / "plain",
        category=AssetCategory.PLAIN_MOTION,
        captured=captured,
    )
    spec_newton = _make_h2r_spec(backend="newton", frax_contact_mode="off")
    with pytest.raises(JobExecutionError) as exc_newton:
        executor(
            spec_newton,
            _make_job_context(tmp_path / "plain", "job:h2r-bad-backend", spec_newton),
        )
    assert exc_newton.value.error.code == "INVALID_PARAMETER"

    spec_legacy = _make_h2r_spec(
        backend="frax",
        frax_profile="legacy",
        frax_contact_mode="support",
    )
    with pytest.raises(JobExecutionError) as exc_legacy:
        executor(
            spec_legacy,
            _make_job_context(tmp_path / "plain", "job:h2r-bad-legacy", spec_legacy),
        )
    assert exc_legacy.value.error.code == "INVALID_PARAMETER"

    captured_scene: dict[str, Any] = {}
    executor_terrain = _make_h2r_executor(
        tmp_path / "terrain",
        category=AssetCategory.TERRAIN_SCENE,
        captured=captured_scene,
    )
    spec_hier = _make_h2r_spec(backend="frax", frax_contact_mode="hierarchical")
    with pytest.raises(JobExecutionError) as exc_terrain:
        executor_terrain(
            spec_hier,
            _make_job_context(tmp_path / "terrain", "job:h2r-bad-terrain", spec_hier),
        )
    assert exc_terrain.value.error.code == "INVALID_PARAMETER"
    assert "retarget_kwargs" not in captured_scene

    captured_loaded_scene: dict[str, Any] = {}
    executor_loaded_scene = _make_h2r_executor(
        tmp_path / "loaded-scene",
        category=AssetCategory.PLAIN_MOTION,
        motion=_StubMotion(terrain=object()),
        captured=captured_loaded_scene,
    )
    with pytest.raises(JobExecutionError) as exc_loaded_scene:
        executor_loaded_scene(
            spec_hier,
            _make_job_context(tmp_path / "loaded-scene", "job:h2r-bad-loaded-scene", spec_hier),
        )
    assert exc_loaded_scene.value.error.code == "INVALID_PARAMETER"
    assert "retarget_kwargs" not in captured_loaded_scene

    captured_ok_legacy: dict[str, Any] = {}
    executor_ok_legacy = _make_h2r_executor(
        tmp_path / "ok-legacy",
        category=AssetCategory.PLAIN_MOTION,
        retargeted=_StubRetargeted(meta={"frax": {"profile": "legacy", "contact_mode": "off"}}),
        captured=captured_ok_legacy,
    )
    spec_ok_legacy = _make_h2r_spec(
        backend="frax",
        frax_profile="legacy",
        frax_contact_mode="off",
    )
    res_ok_legacy = executor_ok_legacy(
        spec_ok_legacy,
        _make_job_context(tmp_path / "ok-legacy", "job:h2r-ok-legacy", spec_ok_legacy),
    )
    assert captured_ok_legacy["retarget_kwargs"]["frax_profile"] == "legacy"
    assert captured_ok_legacy["retarget_kwargs"]["frax_contact_mode"] == "off"
    assert res_ok_legacy.summary["frax_profile"] == "legacy"
    assert res_ok_legacy.summary["frax_contact_mode"] == "off"

    captured_ok_scene: dict[str, Any] = {}
    executor_ok_scene = _make_h2r_executor(
        tmp_path / "ok-scene",
        category=AssetCategory.OBJECT_INTERACTION,
        motion=_StubMotion(objects=(object(),)),
        retargeted=_StubRetargeted(meta={"frax": {"profile": "emr", "contact_mode": "support"}}),
        captured=captured_ok_scene,
    )
    spec_ok_scene = _make_h2r_spec(backend="frax", frax_contact_mode="support")
    res_ok_scene = executor_ok_scene(
        spec_ok_scene,
        _make_job_context(tmp_path / "ok-scene", "job:h2r-ok-scene", spec_ok_scene),
    )
    assert "frax_profile" not in captured_ok_scene["retarget_kwargs"]
    assert captured_ok_scene["retarget_kwargs"]["frax_contact_mode"] == "support"
    assert res_ok_scene.summary["frax_profile"] == "emr"
    assert res_ok_scene.summary["frax_contact_mode"] == "support"


def test_r2r_executor_forwards_frax_contact_mode_and_exposes_effective_meta(
    tmp_path: Path,
) -> None:
    captured_hier: dict[str, Any] = {}
    executor_hier = _make_r2r_executor(
        tmp_path / "hier",
        retargeted=_StubRetargeted(
            meta={
                "frax": {
                    "profile": "emr",
                    "contact_mode": "hierarchical",
                    "qp_hierarchy_attempts": 12,
                    "qp_hierarchy_fallbacks": 0,
                }
            }
        ),
        captured=captured_hier,
    )
    spec_hier = _make_r2r_spec(
        backend="frax",
        frax_profile="emr",
        frax_contact_mode="hierarchical",
    )
    res_hier = executor_hier(
        spec_hier,
        _make_job_context(tmp_path / "hier", "job:r2r-hier", spec_hier),
    )
    assert captured_hier["r2r_kwargs"]["frax_profile"] == "emr"
    assert captured_hier["r2r_kwargs"]["frax_contact_mode"] == "hierarchical"
    assert res_hier.summary["frax_profile"] == "emr"
    assert res_hier.summary["frax_contact_mode"] == "hierarchical"
    assert res_hier.summary["qp_hierarchy_attempts"] == 12
    assert res_hier.summary["qp_hierarchy_fallbacks"] == 0
    assert type(res_hier.summary["qp_hierarchy_fallbacks"]) is int

    captured_omitted: dict[str, Any] = {}
    executor_omitted = _make_r2r_executor(
        tmp_path / "omitted",
        retargeted=_StubRetargeted(
            meta={
                "frax": {
                    "profile": "emr",
                    "contact_mode": "support",
                    "window_repair": {"enabled": True},
                }
            }
        ),
        captured=captured_omitted,
    )
    spec_omitted = _make_r2r_spec(backend="frax")
    res_omitted = executor_omitted(
        spec_omitted,
        _make_job_context(tmp_path / "omitted", "job:r2r-omitted", spec_omitted),
    )
    assert "frax_profile" not in captured_omitted["r2r_kwargs"]
    assert "frax_contact_mode" not in captured_omitted["r2r_kwargs"]
    assert res_omitted.summary["frax_profile"] == "emr"
    assert res_omitted.summary["frax_contact_mode"] == "support"
    assert res_omitted.summary["window_repair"] is True
    assert "qp_hierarchy_attempts" not in res_omitted.summary
    assert "qp_hierarchy_fallbacks" not in res_omitted.summary

    spec_bad_backend = _make_r2r_spec(backend="newton", frax_contact_mode="support")
    with pytest.raises(JobExecutionError) as exc_backend:
        executor_omitted(
            spec_bad_backend,
            _make_job_context(tmp_path / "omitted", "job:r2r-bad-backend", spec_bad_backend),
        )
    assert exc_backend.value.error.code == "INVALID_PARAMETER"

    spec_bad_legacy = _make_r2r_spec(
        backend="frax",
        frax_profile="legacy",
        frax_contact_mode="support",
    )
    with pytest.raises(JobExecutionError) as exc_legacy:
        executor_omitted(
            spec_bad_legacy,
            _make_job_context(tmp_path / "omitted", "job:r2r-bad-legacy", spec_bad_legacy),
        )
    assert exc_legacy.value.error.code == "INVALID_PARAMETER"


def test_retarget_single_propagates_and_validates_frax_contact_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hhtools.application.retarget as app_retarget
    import hhtools.retarget.calibration as retarget_calibration
    from hhtools.robot import retarget_profile

    captured: dict[str, Any] = {}
    _install_fake_frax_backend(monkeypatch, captured)
    monkeypatch.setattr(app_retarget, "_require_frax_package", lambda: None)
    monkeypatch.setattr(app_retarget, "_scene_pipeline_scaler", lambda *a, **kw: object())
    monkeypatch.setattr(
        retarget_calibration, "resolve_preset_calibration_file", lambda *a, **kw: None
    )
    monkeypatch.setattr(
        retarget_profile, "bundled_scaler_path", lambda *a, **kw: Path("scaler.yaml")
    )
    monkeypatch.setattr(
        retarget_profile, "resolve_retarget_scaler_config", lambda *a, **kw: object()
    )
    monkeypatch.setattr(
        retarget_profile, "build_feet_stabilizer_config", lambda *a, **kw: object()
    )
    monkeypatch.setattr(
        retarget_profile, "build_pipeline_config_for_preset", lambda *a, **kw: object()
    )

    preset = SimpleNamespace(name="rp1")
    flat_motion = _StubMotion()
    scene_motion = _StubMotion(terrain=object())

    # Flat: contact_mode only (profile omitted -> not passed in overrides).
    captured.clear()
    app_retarget._retarget_single(
        object(),
        "rp1",
        flat_motion,
        "smpl",
        "frax",
        24,
        1.7,
        None,
        None,
        preset=preset,
        frax_contact_mode="HIERARCHICAL",
    )
    assert captured["config_overrides"] == {"contact_mode": "hierarchical"}
    assert captured["flat_pipeline_kwargs"]["frax_config"].contact_mode == "hierarchical"

    # Flat: both omitted -> frax_config remains None (preset/profile default path).
    captured.clear()
    app_retarget._retarget_single(
        object(),
        "rp1",
        flat_motion,
        "smpl",
        "frax",
        24,
        1.7,
        None,
        None,
        preset=preset,
    )
    assert "config_overrides" not in captured
    assert captured["flat_pipeline_kwargs"]["frax_config"] is None

    # Scene: contact_mode only (profile omitted -> scene_config stays None, contact_mode passed).
    captured.clear()
    app_retarget._retarget_single(
        object(),
        "rp1",
        scene_motion,
        "smpl",
        "frax",
        24,
        1.7,
        None,
        None,
        preset=preset,
        frax_contact_mode="support",
    )
    assert captured["config_overrides"] == {"contact_mode": "support"}
    assert captured["scene_pipeline_kwargs"]["frax_config"].contact_mode == "support"
    assert captured["scene_pipeline_kwargs"]["scene_config"] is None

    # Scene: explicit legacy + off.
    captured.clear()
    app_retarget._retarget_single(
        object(),
        "rp1",
        scene_motion,
        "smpl",
        "frax",
        24,
        1.7,
        None,
        None,
        preset=preset,
        frax_profile="legacy",
        frax_contact_mode="off",
    )
    assert captured["config_overrides"] == {"profile": "legacy", "contact_mode": "off"}
    assert captured["scene_profile"] == "legacy"

    # Scene: both omitted -> frax_config and scene_config stay None.
    captured.clear()
    app_retarget._retarget_single(
        object(),
        "rp1",
        scene_motion,
        "smpl",
        "frax",
        24,
        1.7,
        None,
        None,
        preset=preset,
    )
    assert "config_overrides" not in captured
    assert captured["scene_pipeline_kwargs"]["frax_config"] is None
    assert captured["scene_pipeline_kwargs"]["scene_config"] is None

    # Rejections: non-frax, legacy + non-off, scene + hierarchical, malformed values.
    for backend_name, motion_in, kwargs in (
        ("newton", flat_motion, {"frax_contact_mode": "off"}),
        ("interaction_mesh", scene_motion, {"frax_contact_mode": "support"}),
        ("frax", flat_motion, {"frax_profile": "legacy", "frax_contact_mode": "support"}),
        ("frax", flat_motion, {"frax_profile": "legacy", "frax_contact_mode": "hierarchical"}),
        ("frax", scene_motion, {"frax_contact_mode": "hierarchical"}),
        ("frax", _StubMotion(objects=(object(),)), {"frax_contact_mode": "hierarchical"}),
        ("frax", flat_motion, {"frax_contact_mode": ""}),
        ("frax", flat_motion, {"frax_contact_mode": "unknown"}),
        ("frax", flat_motion, {"frax_contact_mode": False}),
    ):
        with pytest.raises(ValueError):
            app_retarget._retarget_single(
                object(),
                "rp1",
                motion_in,
                "smpl",
                backend_name,
                24,
                1.7,
                None,
                None,
                preset=preset,
                **kwargs,
            )


def test_retarget_robot_to_robot_propagates_and_validates_frax_contact_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hhtools.retarget.frax_backend.config as real_frax_config
    import hhtools.retarget.newton_basic.scaler as nb_scaler
    import hhtools.retarget.robot_to_robot as r2r
    from hhtools.robot import retarget_profile

    captured: dict[str, Any] = {}
    _install_fake_frax_backend(monkeypatch, captured)
    monkeypatch.setattr(r2r, "_ensure_r2r_source_geometry_meta", lambda s, m: m)
    monkeypatch.setattr(
        r2r,
        "_build_scaler_config",
        lambda s, t, c: (object(), SimpleNamespace(joint_names=("hips",), height_m=1.7)),
    )
    monkeypatch.setattr(
        r2r, "_adjust_scaler_config_for_declared_sole_floor", lambda cfg, s, m: cfg
    )
    monkeypatch.setattr(nb_scaler, "HumanToRobotScaler", lambda *a, **kw: object())
    monkeypatch.setattr(
        retarget_profile, "build_feet_stabilizer_config", lambda *a, **kw: object()
    )
    monkeypatch.setattr(
        retarget_profile,
        "build_pipeline_config_for_preset",
        lambda *a, **kw: _StubPipelineConfig(),
    )

    source_model = SimpleNamespace(preset=SimpleNamespace(name="src_bot"))
    target_model = SimpleNamespace(preset=SimpleNamespace(name="tgt_bot"))
    flat_motion = _StubMotion()
    scene_motion = _StubMotion(objects=(object(),))

    # Flat: contact_mode only (profile omitted).
    captured.clear()
    r2r.retarget_robot_to_robot(
        source_model,  # type: ignore[arg-type]
        target_model,  # type: ignore[arg-type]
        calibrated_joint_q={"hip": 0.0},
        source_motion=flat_motion,  # type: ignore[arg-type]
        backend="frax",
        frax_contact_mode="hierarchical",
    )
    assert captured["config_overrides"] == {"contact_mode": "hierarchical"}
    assert captured["flat_pipeline_kwargs"]["frax_config"].contact_mode == "hierarchical"

    # Flat: both omitted -> frax_config remains None.
    captured.clear()
    r2r.retarget_robot_to_robot(
        source_model,  # type: ignore[arg-type]
        target_model,  # type: ignore[arg-type]
        calibrated_joint_q={"hip": 0.0},
        source_motion=flat_motion,  # type: ignore[arg-type]
        backend="frax",
    )
    assert "config_overrides" not in captured
    assert captured["flat_pipeline_kwargs"]["frax_config"] is None

    # Flat: explicit FraxConfig overridden via frax_contact_mode.
    captured.clear()
    r2r.retarget_robot_to_robot(
        source_model,  # type: ignore[arg-type]
        target_model,  # type: ignore[arg-type]
        calibrated_joint_q={"hip": 0.0},
        source_motion=flat_motion,  # type: ignore[arg-type]
        backend="frax",
        frax_config=real_frax_config.FraxConfig.from_profile("emr", contact_mode="support"),
        frax_contact_mode="off",
    )
    assert captured["flat_pipeline_kwargs"]["frax_config"].contact_mode == "off"

    # Scene: contact_mode only (profile omitted -> scene_config stays None).
    captured.clear()
    r2r.retarget_robot_to_robot(
        source_model,  # type: ignore[arg-type]
        target_model,  # type: ignore[arg-type]
        calibrated_joint_q={"hip": 0.0},
        source_motion=scene_motion,  # type: ignore[arg-type]
        backend="frax",
        frax_contact_mode="support",
    )
    assert captured["config_overrides"] == {"contact_mode": "support"}
    assert captured["scene_pipeline_kwargs"]["frax_config"].contact_mode == "support"
    assert captured["scene_pipeline_kwargs"]["scene_config"] is None

    # Scene: explicit legacy + off.
    captured.clear()
    r2r.retarget_robot_to_robot(
        source_model,  # type: ignore[arg-type]
        target_model,  # type: ignore[arg-type]
        calibrated_joint_q={"hip": 0.0},
        source_motion=scene_motion,  # type: ignore[arg-type]
        backend="frax",
        frax_profile="legacy",
        frax_contact_mode="off",
    )
    assert captured["config_overrides"] == {"profile": "legacy", "contact_mode": "off"}
    assert captured["scene_profile"] == "legacy"

    # Rejections: non-frax, legacy + non-off, scene + hierarchical, malformed values.
    for backend_name, motion_in, kwargs in (
        ("newton", flat_motion, {"frax_contact_mode": "off"}),
        ("interaction_mesh", scene_motion, {"frax_contact_mode": "support"}),
        ("frax", flat_motion, {"frax_profile": "legacy", "frax_contact_mode": "support"}),
        ("frax", flat_motion, {"frax_profile": "legacy", "frax_contact_mode": "hierarchical"}),
        (
            "frax",
            flat_motion,
            {
                "frax_config": real_frax_config.FraxConfig.from_profile("legacy"),
                "frax_contact_mode": "support",
            },
        ),
        ("frax", scene_motion, {"frax_contact_mode": "hierarchical"}),
        (
            "frax",
            scene_motion,
            {
                "frax_config": real_frax_config.FraxConfig.from_profile(
                    "emr", contact_mode="hierarchical"
                )
            },
        ),
        ("frax", flat_motion, {"frax_contact_mode": ""}),
        ("frax", flat_motion, {"frax_contact_mode": "unknown"}),
        ("frax", flat_motion, {"frax_contact_mode": False}),
    ):
        with pytest.raises(ValueError):
            r2r.retarget_robot_to_robot(
                source_model,  # type: ignore[arg-type]
                target_model,  # type: ignore[arg-type]
                calibrated_joint_q={"hip": 0.0},
                source_motion=motion_in,  # type: ignore[arg-type]
                backend=backend_name,
                **kwargs,
            )
