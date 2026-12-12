"""Shared contact option validation before Agent admission, without a solver."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hhtools.contracts import (
    AgentH2RExecutionParameters,
    AgentR2RExecutionParameters,
    AssetCategory,
    AssetInspection,
    AssetKind,
    BackendCapability,
    InspectionStatus,
    RetargetPreflightRequest,
)
from hhtools.contracts.execution import normalize_frax_contact_mode
from hhtools.robot.base import RobotPreset
from hhtools.services import preflight as h2r_preflight
from hhtools.services.legacy_job_upgrade import LegacyJobUpgradeError, _parameters

_DUMMY_ASSET_ID = "asset:sha256:" + "a" * 64


def _h2r_exec_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "backend": "frax",
        "run_mode": "smoke",
        "limit_frames": 30,
        "human_height": 1.65,
        "foot_clamp_anti_penetration": False,
        "reference": "smpl",
        "retarget_profile": "calibration",
        "output_format": "csv",
    }
    payload.update(overrides)
    return payload


def _r2r_exec_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "backend": "frax",
        "run_mode": "smoke",
        "limit_frames": 1,
        "output_format": "csv",
        "trajectory_profile": "mimic",
    }
    payload.update(overrides)
    return payload


def _plain_motion_inspection(
    *,
    category: AssetCategory = AssetCategory.PLAIN_MOTION,
    has_terrain: bool = False,
    has_object: bool = False,
) -> AssetInspection:
    return AssetInspection(
        asset_id=_DUMMY_ASSET_ID,
        status=InspectionStatus.VALID,
        kind=AssetKind.MOTION_BUNDLE,
        category=category,
        source_format="npz",
        reference_model="smpl",
        frame_count=48,
        frame_rate_hz=30.0,
        has_terrain=has_terrain,
        has_object=has_object,
        metadata={"content_parsed": True},
    )


@pytest.mark.parametrize(
    ("model", "make"),
    [
        (AgentH2RExecutionParameters, _h2r_exec_payload),
        (AgentR2RExecutionParameters, _r2r_exec_payload),
    ],
)
def test_execution_contact_options(model, make) -> None:
    assert model.model_validate(make()).frax_contact_mode is None
    for mode in ("support", "off", "hierarchical"):
        values = make(frax_contact_mode=f" {mode.upper()} ")
        assert model.model_validate(values).frax_contact_mode == mode
        with pytest.raises(ValidationError, match="frax_contact_mode"):
            model.model_validate({**values, "backend": "newton"})
        if mode != "off":
            with pytest.raises(ValidationError, match="legacy"):
                model.model_validate({**values, "frax_profile": "legacy"})


@pytest.mark.parametrize("value", ["", "   ", "yes", True, False, 0, 1.0, {}, ["off"]])
def test_contact_option_is_a_strict_enum(value) -> None:
    with pytest.raises(ValueError, match="frax_contact_mode"):
        normalize_frax_contact_mode(value)


@pytest.mark.parametrize(
    "scene",
    [
        {"category": AssetCategory.OBJECT_INTERACTION},
        {"category": AssetCategory.TERRAIN_SCENE},
        {"has_terrain": True},
        {"has_object": True},
    ],
)
def test_hierarchical_rejected_before_scene_plan_creation(scene) -> None:
    with pytest.raises(h2r_preflight._PreflightFailureError) as caught:
        h2r_preflight._normalize_parameters(
            RetargetPreflightRequest(
                motion_asset_id=_DUMMY_ASSET_ID,
                robot_id="g1",
                backend="frax",
                parameters={"frax_contact_mode": "hierarchical"},
            ),
            _plain_motion_inspection(**scene),
            backend=BackendCapability(backend_id="frax", display_name="FRAX", available=True),
            reference="smpl",
            profile_source="calibration",
            default_human_height=1.65,
        )
    assert caught.value.error.code == "INVALID_PARAMETER"
    assert caught.value.error.details["parameter"] == "frax_contact_mode"


def test_preset_precedence_is_frozen_before_hashing() -> None:
    preset = RobotPreset(
        name="robot",
        display_name="Robot",
        root_dir=Path("."),
        urdf_path=None,
        meta={"retarget": {"frax": {"contact_mode": "off"}}},
    )
    params = {}
    h2r_preflight._resolve_frax_contact(params, preset, scene=False)
    assert params == {"frax_profile": "emr", "frax_contact_mode": "off"}
    params = {"frax_contact_mode": "support"}
    h2r_preflight._resolve_frax_contact(params, preset, scene=True)
    assert params["frax_contact_mode"] == "support"
    with pytest.raises(h2r_preflight._PreflightFailureError) as caught:
        h2r_preflight._resolve_frax_contact({"window_repair": True}, preset, scene=True)
    assert caught.value.error.details["parameter"] == "window_repair"
    preset.meta["retarget"]["frax"]["contact_mode"] = "hierarchical"
    with pytest.raises(h2r_preflight._PreflightFailureError):
        h2r_preflight._resolve_frax_contact({}, preset, scene=True)


def test_legacy_upgrade_propagates_contact_override() -> None:
    request = {"frax_contact_mode": " OFF "}
    assert _parameters(request, "frax")["frax_contact_mode"] == "off"
    with pytest.raises(LegacyJobUpgradeError):
        _parameters(request, "newton")
