# SPDX-FileCopyrightText: Copyright (c) 2026 hhtools contributors
# SPDX-License-Identifier: Apache-2.0
"""Analytical ground-truth tests for ``hhtools.analysis.emr_eval``."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from hhtools.analysis.emr_eval import (
    EMREvalResult,
    _resolve_contact_mask,
    check_pareto_gate,
    detect_source_contacts,
    evaluate_retargeted_motion,
    summarize_ab_comparison,
)
from hhtools.core.hierarchy import Hierarchy
from hhtools.core.motion import Motion
from hhtools.retarget.retarget_result import IKTargetTrace, RetargetedMotion

mujoco = pytest.importorskip("mujoco")


_MINI_BIPED_URDF = """<?xml version="1.0"?>
<robot name="mini_biped">
  <link name="pelvis">
    <inertial>
      <origin xyz="0 0 0"/>
      <mass value="5.0"/>
      <inertia ixx="0.05" ixy="0" ixz="0" iyy="0.05" iyz="0" izz="0.05"/>
    </inertial>
    <collision>
      <origin xyz="0 0 0"/>
      <geometry><box size="0.16 0.24 0.16"/></geometry>
    </collision>
  </link>

  <link name="left_hip_link">
    <inertial><origin xyz="0 0 -0.15"/><mass value="2.0"/>
      <inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/>
    </inertial>
    <collision>
      <origin xyz="0 0 -0.15"/>
      <geometry><box size="0.08 0.08 0.26"/></geometry>
    </collision>
  </link>
  <joint name="left_hip_pitch" type="revolute">
    <parent link="pelvis"/><child link="left_hip_link"/>
    <origin xyz="0 0.10 -0.08"/>
    <axis xyz="0 1 0"/>
    <limit lower="-1.5" upper="1.5" effort="50" velocity="10"/>
  </joint>

  <link name="left_foot_link">
    <inertial><origin xyz="0 0 -0.02"/><mass value="1.0"/>
      <inertia ixx="0.005" ixy="0" ixz="0" iyy="0.005" iyz="0" izz="0.005"/>
    </inertial>
    <collision>
      <origin xyz="0 0 -0.02"/>
      <geometry><box size="0.20 0.10 0.04"/></geometry>
    </collision>
  </link>
  <joint name="left_ankle_pitch" type="revolute">
    <parent link="left_hip_link"/><child link="left_foot_link"/>
    <origin xyz="0 0 -0.32"/>
    <axis xyz="0 1 0"/>
    <limit lower="-1.0" upper="1.0" effort="30" velocity="10"/>
  </joint>

  <link name="right_hip_link">
    <inertial><origin xyz="0 0 -0.15"/><mass value="2.0"/>
      <inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/>
    </inertial>
    <collision>
      <origin xyz="0 0 -0.15"/>
      <geometry><box size="0.08 0.08 0.26"/></geometry>
    </collision>
  </link>
  <joint name="right_hip_pitch" type="revolute">
    <parent link="pelvis"/><child link="right_hip_link"/>
    <origin xyz="0 -0.10 -0.08"/>
    <axis xyz="0 1 0"/>
    <limit lower="-1.5" upper="1.5" effort="50" velocity="10"/>
  </joint>

  <link name="right_foot_link">
    <inertial><origin xyz="0 0 -0.02"/><mass value="1.0"/>
      <inertia ixx="0.005" ixy="0" ixz="0" iyy="0.005" iyz="0" izz="0.005"/>
    </inertial>
    <collision>
      <origin xyz="0 0 -0.02"/>
      <geometry><box size="0.20 0.10 0.04"/></geometry>
    </collision>
  </link>
  <joint name="right_ankle_pitch" type="revolute">
    <parent link="right_hip_link"/><child link="right_foot_link"/>
    <origin xyz="0 0 -0.32"/>
    <axis xyz="0 1 0"/>
    <limit lower="-1.0" upper="1.0" effort="30" velocity="10"/>
  </joint>

  <link name="left_arm_link">
    <inertial><origin xyz="0 0 -0.12"/><mass value="1.0"/>
      <inertia ixx="0.005" ixy="0" ixz="0" iyy="0.005" iyz="0" izz="0.005"/>
    </inertial>
    <collision>
      <origin xyz="0 0 -0.12"/>
      <geometry><box size="0.06 0.06 0.20"/></geometry>
    </collision>
  </link>
  <joint name="left_shoulder_roll" type="revolute">
    <parent link="pelvis"/><child link="left_arm_link"/>
    <origin xyz="0 0.22 0.04"/>
    <axis xyz="1 0 0"/>
    <limit lower="-2.0" upper="2.0" effort="30" velocity="10"/>
  </joint>

  <link name="left_hand_link">
    <inertial><origin xyz="0 0 -0.04"/><mass value="0.5"/>
      <inertia ixx="0.002" ixy="0" ixz="0" iyy="0.002" iyz="0" izz="0.002"/>
    </inertial>
    <collision>
      <origin xyz="0 0 -0.04"/>
      <geometry><box size="0.06 0.06 0.08"/></geometry>
    </collision>
  </link>
  <joint name="left_elbow_roll" type="revolute">
    <parent link="left_arm_link"/><child link="left_hand_link"/>
    <origin xyz="0 0 -0.24"/>
    <axis xyz="1 0 0"/>
    <limit lower="-2.0" upper="2.0" effort="20" velocity="10"/>
  </joint>
</robot>
"""


@pytest.fixture()
def mini_biped(tmp_path: Path):
    from hhtools.robot.base import RobotPreset
    from hhtools.robot.loader import load_robot

    urdf_path = tmp_path / "mini_biped.urdf"
    urdf_path.write_text(_MINI_BIPED_URDF, encoding="utf-8")
    preset = RobotPreset(
        name="mini_biped",
        display_name="Mini Biped",
        root_dir=tmp_path,
        urdf_path=urdf_path,
        dof_order=[
            "left_hip_pitch",
            "left_ankle_pitch",
            "right_hip_pitch",
            "right_ankle_pitch",
            "left_shoulder_roll",
            "left_elbow_roll",
        ],
        ik_map={
            "hips": "pelvis",
            "left_hip": "left_hip_link",
            "left_ankle": "left_foot_link",
            "right_hip": "right_hip_link",
            "right_ankle": "right_foot_link",
            "left_shoulder": "left_arm_link",
            "left_elbow": "left_hand_link",
        },
        feet={
            "left_contact_link": "left_foot_link",
            "right_contact_link": "right_foot_link",
            "ground_z": 0.0,
            "foot_height": 0.04,
        },
    )
    return load_robot(preset)


def _standing_joint_q(n_frames: int, root_z: float = 0.44) -> np.ndarray:
    """At zero DOFs, foot box bottom sits at root_z - 0.08 - 0.32 - 0.04 = root_z - 0.44."""
    q = np.zeros((n_frames, 7 + 6), dtype=np.float32)
    q[:, 2] = root_z
    q[:, 6] = 1.0  # xyzw identity
    return q


def _wrap(q: np.ndarray, fps: float = 30.0, **kwargs) -> RetargetedMotion:
    return RetargetedMotion(
        name=kwargs.pop("name", "test_clip"),
        joint_q=q,
        sample_rate=fps,
        dof_names=(
            "left_hip_pitch",
            "left_ankle_pitch",
            "right_hip_pitch",
            "right_ankle_pitch",
            "left_shoulder_roll",
            "left_elbow_roll",
        ),
        **kwargs,
    )


def test_floor_penetration_float_and_slide_exact(mini_biped):
    n = 12
    contact = np.ones((n, 2), dtype=bool)

    # 1. Exact standing on z = 0: zero penetration, zero float, zero slide.
    res_ok = evaluate_retargeted_motion(
        mini_biped, _wrap(_standing_joint_q(n, root_z=0.44)), source_contact=contact
    )
    assert res_ok.floor_pen_max_mm == pytest.approx(0.0, abs=1e-4)
    assert res_ok.foot_contact_at_2cm == pytest.approx(1.0)
    assert res_ok.float_rate == pytest.approx(0.0)
    assert res_ok.foot_slide_mm == pytest.approx(0.0, abs=1e-4)

    # 2. Sink 10 mm into floor -> exact 10 mm penetration across all thresholds < 10 mm.
    res_pen = evaluate_retargeted_motion(
        mini_biped, _wrap(_standing_joint_q(n, root_z=0.43)), source_contact=contact
    )
    assert res_pen.foot_floor_pen_max_mm == pytest.approx(10.0, abs=0.05)
    assert res_pen.foot_floor_pen_rate_5mm == pytest.approx(1.0)
    assert res_pen.body_floor_pen_max_mm == pytest.approx(0.0, abs=1e-4)

    # 3. Float 50 mm above floor during contact -> float_rate = 1.0, Foot@2 = 0.0.
    res_flt = evaluate_retargeted_motion(
        mini_biped, _wrap(_standing_joint_q(n, root_z=0.49)), source_contact=contact
    )
    assert res_flt.float_rate == pytest.approx(1.0)
    assert res_flt.foot_contact_at_2cm == pytest.approx(0.0)

    # 4. Slide horizontally at 20 mm/frame (0.6 m/s at 30 fps) on z = 0.
    q_slide = _standing_joint_q(n, root_z=0.44)
    q_slide[:, 0] = np.arange(n, dtype=np.float32) * 0.02
    res_slide = evaluate_retargeted_motion(
        mini_biped, _wrap(q_slide, fps=30.0), source_contact=contact
    )
    assert res_slide.foot_slide_mm == pytest.approx(20.0, abs=0.1)
    assert res_slide.foot_slide_mps == pytest.approx(0.6, abs=1e-3)


def test_independent_self_collision_and_proxy_gap(mini_biped):
    n = 6
    q = _standing_joint_q(n, root_z=0.44)
    # Zero pose: non-adjacent links (hand vs pelvis/hip) are clear.
    res_clear = evaluate_retargeted_motion(mini_biped, _wrap(q))
    assert res_clear.eval_self_pair_count > 0
    assert res_clear.self_pen_max_mm == pytest.approx(0.0, abs=1e-4)

    # Swing left arm inward (-0.6 rad around +X moves -Z arm toward -Y into left_hip_link).
    q_hit = q.copy()
    q_hit[:, 7 + 4] = -0.6
    res_hit = evaluate_retargeted_motion(mini_biped, _wrap(q_hit))
    assert res_hit.self_pen_max_mm > 10.0
    assert res_hit.self_pen_rate_10mm == pytest.approx(1.0)

    # Proxy-vs-mesh floor gap: foot proxy points sit 5 mm above the real bottom (-0.035 vs -0.04).
    proxy_pts = {
        "left_foot_link": np.array([[0.0, 0.0, -0.035]]),
        "right_foot_link": np.array([[0.0, 0.0, -0.035]]),
    }
    res_proxy = evaluate_retargeted_motion(mini_biped, _wrap(q), proxy_floor_points=proxy_pts)
    assert res_proxy.proxy_diagnostic is not None
    assert res_proxy.proxy_diagnostic.proxy_vs_mesh_floor_max_gap_mm == pytest.approx(5.0, abs=0.05)


def test_jerk_jumps_limits_and_fidelity_exact(mini_biped):
    fps = 50.0
    dt = 1.0 / fps
    n = 20
    t = np.arange(n, dtype=np.float64) * dt

    # Cubic trajectory on joint 0: q(t) = (1/6) * J * t^3 => constant third derivative = J.
    jerk_true = 12.0
    q = _standing_joint_q(n, root_z=0.44).astype(np.float64)
    q[:, 7] = (1.0 / 6.0) * jerk_true * (t**3)
    res_smooth = evaluate_retargeted_motion(
        mini_biped,
        _wrap(q.astype(np.float32), fps=fps, meta={"frax": {"compile_s": 1.25, "solve_s": 0.1}}),
    )
    assert res_smooth.joint_jerk == pytest.approx(jerk_true, rel=1e-3)
    assert res_smooth.compile_s == pytest.approx(1.25)
    assert res_smooth.solve_s == pytest.approx(0.1)
    assert res_smooth.steady_fps == pytest.approx(200.0)

    # Inject a 0.8 rad unexplained single-frame jump on left_hip_pitch while source is stationary.
    q_jump = _standing_joint_q(n, root_z=0.44)
    q_jump[5:, 7] = 0.8
    # Also exceed upper limit (1.5 rad) on frame 10 by 0.2 rad.
    q_jump[10, 7] = 1.7
    hier = Hierarchy.from_parent_names(["hips", "left_hip"], [None, "hips"])
    src = Motion(
        name="static_src",
        hierarchy=hier,
        positions=np.zeros((n, 2, 3), dtype=np.float32),
        quaternions=np.tile(np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32), (n, 2, 1)),
        framerate=fps,
    )
    res_jump = evaluate_retargeted_motion(mini_biped, _wrap(q_jump, fps=fps), source_motion=src)
    assert res_jump.unexplained_jump_rate > 0.0
    assert res_jump.limit_violation_rad == pytest.approx(0.2, abs=1e-4)
    assert res_jump.limit_violation_rate_1mrad == pytest.approx(1.0 / n)

    # Fidelity against raw IK targets: pelvis shifted by +30 mm in X relative to target.
    q_fid = _standing_joint_q(n, root_z=0.44)
    q_fid[:, 0] = 0.03
    tgt_pos = np.zeros((n, 2, 3), dtype=np.float32)
    tgt_pos[:, 0] = [0.0, 0.0, 0.44]  # pelvis target at x=0
    tgt_pos[:, 1] = [0.0, 0.10, 0.04]  # left_foot_link origin at x=0, z=0.04
    raw_trace = IKTargetTrace(
        canonical_names=("hips", "left_ankle"),
        t_body_links=("pelvis", "left_foot_link"),
        link_offsets=np.zeros((2, 3), dtype=np.float32),
        positions=tgt_pos,
    )
    res_fid = evaluate_retargeted_motion(
        mini_biped, _wrap(q_fid, fps=fps), raw_ik_targets=raw_trace
    )
    assert res_fid.raw_targets_provided is True
    assert res_fid.root_drift_mm == pytest.approx(30.0, abs=0.1)
    assert res_fid.g_mpjpe_mm == pytest.approx(30.0, abs=0.1)
    assert res_fid.g_mpjpe_z_aligned_mm == pytest.approx(30.0, abs=0.1)
    assert res_fid.mpjpe_mm == pytest.approx(0.0, abs=0.1)

    # Constant clip-wide vertical Z datum offset (+50 mm): raw g_mpjpe shows 50 mm while
    # Z-aligned g_mpjpe removes the constant vertical shift cleanly (~0 mm) with dZ* = +50 mm.
    q_z = _standing_joint_q(n, root_z=0.49)
    res_z = evaluate_retargeted_motion(mini_biped, _wrap(q_z, fps=fps), raw_ik_targets=raw_trace)
    assert res_z.g_mpjpe_mm == pytest.approx(50.0, abs=0.1)
    assert res_z.g_mpjpe_z_aligned_mm == pytest.approx(0.0, abs=0.1)
    assert res_z.g_mpjpe_z_aligned_mm <= res_z.g_mpjpe_mm + 1e-9
    assert res_z.g_mpjpe_z_shift_mm == pytest.approx(50.0, abs=0.1)
    assert res_z.mpjpe_mm == pytest.approx(0.0, abs=0.1)


def test_source_contact_detection_and_pareto_gate():
    n = 30
    pos = np.zeros((n, 2, 3), dtype=np.float64)
    # Foot 0 stays planted on ground; foot 1 lifts to 0.15 m for frames 10..20.
    pos[10:20, 1, 2] = 0.15
    mask = detect_source_contacts(pos, fps=30.0, ankle_indices=(0, 1), min_frames=3)
    assert mask[:, 0].all()
    assert not mask[10:20, 1].any()
    assert mask[:9, 1].all()

    base = [
        EMREvalResult(
            clip_name=f"c{i}",
            robot_name="rp1",
            num_frames=100,
            fps=30.0,
            contact_source="source_h2r",
            raw_targets_provided=True,
            floor_pen_rate_2mm=0.20,
            self_pen_rate_10mm=0.10,
            foot_slide_mm=10.0,
            float_rate=0.15,
            mpjpe_mm=30.0,
            g_mpjpe_mm=40.0,
            joint_jerk=500.0,
            steady_fps=200.0,
        )
        for i in range(4)
    ]
    good_cand = [
        EMREvalResult(
            clip_name=f"c{i}",
            robot_name="rp1",
            num_frames=100,
            fps=30.0,
            contact_source="source_h2r",
            raw_targets_provided=True,
            floor_pen_rate_2mm=0.02,
            self_pen_rate_10mm=0.02,
            foot_slide_mm=4.0,
            float_rate=0.05,
            mpjpe_mm=30.5,
            g_mpjpe_mm=40.5,
            joint_jerk=450.0,
            steady_fps=210.0,
        )
        for i in range(4)
    ]
    summary = summarize_ab_comparison(base, good_cand)
    assert summary["floor_pen_rate_2mm"].delta_p95 == pytest.approx(-0.18)

    gate_ok = check_pareto_gate(base, good_cand, min_improvements=3)
    assert gate_ok.passed is True
    assert len(gate_ok.improvements) >= 3

    # Regress mpjpe by 10 mm -> gate must fail.
    bad_cand = [
        EMREvalResult(**{**r.to_dict(), "mpjpe_mm": 45.0, "proxy_diagnostic": None})
        for r in good_cand
    ]
    gate_bad = check_pareto_gate(base, bad_cand, min_improvements=1)
    assert gate_bad.passed is False
    assert any("mpjpe_mm" in msg for msg in gate_bad.regressions)

    # Candidate with nonfinite_fallback_frames > 0 must hard-fail even if joint_q was sanitized.
    nan_fb_cand = [
        EMREvalResult(**{**r.to_dict(), "nonfinite_fallback_frames": 2, "proxy_diagnostic": None})
        for r in good_cand
    ]
    gate_fb = check_pareto_gate(base, nan_fb_cand, min_improvements=1)
    assert gate_fb.passed is False
    assert any("nonfinite_fallback_frames" in msg for msg in gate_fb.hard_failures)

    # Explicit per-metric relative tolerances: default steady_fps rel_tol is 0.05 (strict);
    # callers can pass p95_rel_tols={"steady_fps": 0.50} and inspect applied_rel_tols.
    slower_cand = [
        EMREvalResult(**{**r.to_dict(), "steady_fps": 140.0, "proxy_diagnostic": None})
        for r in good_cand
    ]
    gate_strict = check_pareto_gate(base, slower_cand, min_improvements=1)
    assert gate_strict.passed is False
    assert gate_strict.applied_rel_tols["steady_fps"] == pytest.approx(0.05)
    assert any("steady_fps" in msg for msg in gate_strict.regressions)

    gate_budgeted = check_pareto_gate(
        base, slower_cand, p95_rel_tols={"steady_fps": 0.50}, min_improvements=1
    )
    assert gate_budgeted.passed is True
    assert gate_budgeted.applied_rel_tols["steady_fps"] == pytest.approx(0.50)

    # Higher-is-better worst-tail check uses p05 (slowest 5%), catching slow outliers even
    # when the fastest clip stays fast (Neon Chunk 1 P1-2).
    tail_slow_cand = [
        EMREvalResult(
            **{
                **r.to_dict(),
                "steady_fps": 50.0 if idx == 0 else 220.0,
                "proxy_diagnostic": None,
            }
        )
        for idx, r in enumerate(good_cand)
    ]
    gate_tail = check_pareto_gate(
        base, tail_slow_cand, p95_rel_tols={"steady_fps": 0.20}, min_improvements=1
    )
    assert gate_tail.passed is False
    assert any("steady_fps p05" in msg for msg in gate_tail.regressions)

    # Zero-frame candidate hard-fails even with all-zero error metrics.
    empty_cand = [
        EMREvalResult(**{**r.to_dict(), "num_frames": 0, "proxy_diagnostic": None})
        for r in good_cand
    ]
    gate_empty = check_pareto_gate(base, empty_cand, min_improvements=1)
    assert gate_empty.passed is False
    assert any("0 frames" in msg for msg in gate_empty.hard_failures)

    # Dropping a baseline-present gated metric on candidate must hard-fail, never turn FAIL->PASS.
    dropped_cand = [
        EMREvalResult(**{**r.to_dict(), "g_mpjpe_mm": None, "proxy_diagnostic": None})
        for r in good_cand
    ]
    gate_dropped = check_pareto_gate(base, dropped_cand, min_improvements=1)
    assert gate_dropped.passed is False
    assert any(
        "missing/nonfinite" in msg and "g_mpjpe_mm" in msg for msg in gate_dropped.hard_failures
    )

    # Underground-baseline datum alignment: passes when |dZ*| <= base_floor_pen + 5 mm and
    # hard-fails when a candidate floats beyond that bound.
    sunken_base = [
        EMREvalResult(
            **{
                **r.to_dict(),
                "floor_pen_max_mm": 50.0,
                "g_mpjpe_mm": 50.0,
                "g_mpjpe_z_aligned_mm": 50.0,
                "proxy_diagnostic": None,
            }
        )
        for r in base
    ]
    lifted_ok = [
        EMREvalResult(
            **{
                **r.to_dict(),
                "g_mpjpe_mm": 80.0,
                "g_mpjpe_z_aligned_mm": 49.0,
                "g_mpjpe_z_shift_mm": 49.5,
                "proxy_diagnostic": None,
            }
        )
        for r in good_cand
    ]
    gate_datum_ok = check_pareto_gate(
        sunken_base, lifted_ok, min_improvements=1, allow_underground_baseline_datum=True
    )
    assert gate_datum_ok.passed is True
    assert len(gate_datum_ok.datum_adjusted_clips) == len(base)

    lifted_float = [
        EMREvalResult(**{**r.to_dict(), "g_mpjpe_z_shift_mm": 120.0, "proxy_diagnostic": None})
        for r in lifted_ok
    ]
    gate_datum_bad = check_pareto_gate(
        sunken_base, lifted_float, min_improvements=1, allow_underground_baseline_datum=True
    )
    assert gate_datum_bad.passed is False
    assert any("vertical datum shift" in msg for msg in gate_datum_bad.hard_failures)

    # NaN g_mpjpe_z_aligned_mm on a sunken clip MUST hard-fail, never mask another clip's 500 mm
    # regression via NaN percentile!
    mixed_base = [base[0], sunken_base[1]]
    mixed_cand = [
        EMREvalResult(**{**good_cand[0].to_dict(), "g_mpjpe_mm": 500.0, "proxy_diagnostic": None}),
        EMREvalResult(
            **{
                **lifted_ok[1].to_dict(),
                "g_mpjpe_z_aligned_mm": float("nan"),
                "proxy_diagnostic": None,
            }
        ),
    ]
    gate_nan_datum = check_pareto_gate(
        mixed_base, mixed_cand, min_improvements=1, allow_underground_baseline_datum=True
    )
    assert gate_nan_datum.passed is False
    assert any("g_mpjpe_z_aligned_mm" in msg for msg in gate_nan_datum.hard_failures)

    # Baseline invalid datum fields on sunken clips MUST hard-fail (never skip or substitute raw):
    # (a) baseline raw g_mpjpe_mm=None with invalid candidate aligned/shift or 500 mm shift;
    for bad_cand_overrides in (
        {"g_mpjpe_z_aligned_mm": None},
        {"g_mpjpe_z_shift_mm": float("nan")},
        {"g_mpjpe_z_shift_mm": 500.0},
    ):
        g_raw_none = check_pareto_gate(
            [
                EMREvalResult(
                    **{**sunken_base[0].to_dict(), "g_mpjpe_mm": None, "proxy_diagnostic": None}
                )
            ],
            [
                EMREvalResult(
                    **{**lifted_ok[0].to_dict(), **bad_cand_overrides, "proxy_diagnostic": None}
                )
            ],
            min_improvements=1,
            allow_underground_baseline_datum=True,
        )
        assert g_raw_none.passed is False
        assert g_raw_none.hard_failures

    # (b) baseline g_mpjpe_z_aligned_mm=None or NaN must hard-fail, never substitute raw g_mpjpe_mm;
    for bad_base_aligned in (None, float("nan")):
        g_base_aligned = check_pareto_gate(
            [
                EMREvalResult(
                    **{
                        **sunken_base[0].to_dict(),
                        "g_mpjpe_mm": 51.5,
                        "g_mpjpe_z_aligned_mm": bad_base_aligned,
                        "proxy_diagnostic": None,
                    }
                )
            ],
            [lifted_ok[0]],
            min_improvements=1,
            allow_underground_baseline_datum=True,
        )
        assert g_base_aligned.passed is False
        assert any("baseline g_mpjpe_z_aligned_mm" in msg for msg in g_base_aligned.hard_failures)

    # (c) baseline floor_pen_max_mm=+inf or NaN must hard-fail, never create an infinite shift cap.
    for bad_floor_pen in (float("inf"), float("nan")):
        g_inf_floor = check_pareto_gate(
            [
                EMREvalResult(
                    **{
                        **sunken_base[0].to_dict(),
                        "floor_pen_max_mm": bad_floor_pen,
                        "proxy_diagnostic": None,
                    }
                )
            ],
            [
                EMREvalResult(
                    **{
                        **lifted_ok[0].to_dict(),
                        "g_mpjpe_z_shift_mm": 500.0,
                        "proxy_diagnostic": None,
                    }
                )
            ],
            min_improvements=1,
            allow_underground_baseline_datum=True,
        )
        assert g_inf_floor.passed is False
        assert any("baseline floor_pen_max_mm" in msg for msg in g_inf_floor.hard_failures)

    # Dropping foot_slide_mm on one clip must NOT earn improvement credit from the remaining clip.
    base_slide_only = [
        EMREvalResult(
            **{
                **r.to_dict(),
                "floor_pen_rate_2mm": 0.0,
                "self_pen_rate_10mm": 0.0,
                "float_rate": 0.0,
                "proxy_diagnostic": None,
            }
        )
        for r in base[:2]
    ]
    cand_drop_slide = [
        EMREvalResult(
            **{
                **base_slide_only[0].to_dict(),
                "foot_slide_mm": 1.0,
                "proxy_diagnostic": None,
            }
        ),
        EMREvalResult(
            **{
                **base_slide_only[1].to_dict(),
                "foot_slide_mm": float("nan"),
                "proxy_diagnostic": None,
            }
        ),
    ]
    gate_drop_slide = check_pareto_gate(base_slide_only, cand_drop_slide, min_improvements=1)
    assert gate_drop_slide.passed is False
    assert not any("foot_slide_mm" in msg for msg in gate_drop_slide.improvements)


def test_analytic_sphere_floor_rest_overlap_differential_and_lafan_toes(tmp_path: Path):
    """Regression tests for Astra 6.2 P1-3 (rest overlap), P1-4 (analytic sphere), P1-5 (LAFAN)."""
    from hhtools.analysis.emr_eval import _prim_lowest_world_point, _resolve_contact_mask

    # 1. Analytic support of a 100 mm sphere rotated arbitrarily has 0.000 mm error (not 3.39 mm).
    ang = 0.73
    rot_diag = np.array(
        [
            [np.cos(ang), 0.0, np.sin(ang)],
            [0.0, 1.0, 0.0],
            [-np.sin(ang), 0.0, np.cos(ang)],
        ],
        dtype=np.float64,
    )
    z_min, p_w = _prim_lowest_world_point(
        "sphere",
        np.zeros(3),
        np.eye(3),
        np.array([0.10, 0.0, 0.0]),
        rot_diag,
        np.array([0.0, 0.0, 0.095]),
    )
    assert z_min == pytest.approx(-0.005, abs=1e-12)
    assert p_w[2] == pytest.approx(-0.005, abs=1e-12)

    # 2. Sliding sibling spheres starting at 10 mm rest overlap -> 50 mm overlap MUST report 40 mm.
    from hhtools.robot.base import RobotPreset
    from hhtools.robot.loader import load_robot

    urdf = tmp_path / "sliding_siblings.urdf"
    urdf.write_text(
        """<robot name="siblings">
  <link name="base">
    <inertial><mass value="1.0"/>
      <inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial>
    <collision><geometry><box size="0.02 0.02 0.02"/></geometry></collision>
  </link>
  <link name="s1">
    <inertial><mass value="0.5"/>
      <inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial>
    <collision><geometry><sphere radius="0.05"/></geometry></collision>
  </link>
  <link name="s2">
    <inertial><mass value="0.5"/>
      <inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial>
    <collision><geometry><sphere radius="0.05"/></geometry></collision>
  </link>
  <joint name="j1" type="prismatic">
    <parent link="base"/><child link="s1"/><origin xyz="-0.045 0 0.2"/><axis xyz="1 0 0"/>
    <limit lower="-0.1" upper="0.1" effort="10" velocity="5"/>
  </joint>
  <joint name="j2" type="prismatic">
    <parent link="base"/><child link="s2"/><origin xyz="0.045 0 0.2"/><axis xyz="1 0 0"/>
    <limit lower="-0.1" upper="0.1" effort="10" velocity="5"/>
  </joint>
</robot>""",
        encoding="utf-8",
    )
    preset = RobotPreset(
        name="siblings",
        display_name="Siblings",
        root_dir=tmp_path,
        urdf_path=urdf,
        dof_order=["j1", "j2"],
        ik_map={"hips": "base"},
    )
    rob = load_robot(preset)
    # At q=0 centers are 90 mm apart (radii sum 100 mm -> 10 mm rest overlap).
    # Move j1=+0.02, j2=-0.02 -> centers 50 mm apart (50 mm overlap -> 40 mm excess!).
    q = np.zeros((4, 9), dtype=np.float32)
    q[:, 6] = 1.0  # identity xyzw quat
    q[:, 7] = 0.02
    q[:, 8] = -0.02
    rm = RetargetedMotion(
        name="slide",
        joint_q=q,
        sample_rate=30.0,
        dof_names=("j1", "j2"),
        root_coord_count=7,
    )
    ev = evaluate_retargeted_motion(rob, rm)
    assert ev.eval_self_pair_count >= 1
    assert ev.self_pen_max_mm == pytest.approx(40.0, abs=0.5)

    # 2b. 3-body prismatic chain (base -> slider -> tool, 300 mm rest clearance -> 50 mm overlap)
    # MUST NOT be excluded as a rotary gimbal housing; must report 50 mm penetration.
    urdf_chain = tmp_path / "prismatic_chain.urdf"
    urdf_chain.write_text(
        """<robot name="pchain">
  <link name="base">
    <inertial><mass value="1.0"/>
      <inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial>
    <collision><geometry><sphere radius="0.05"/></geometry></collision>
  </link>
  <link name="slider">
    <inertial><mass value="0.5"/>
      <inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial>
    <collision><geometry><box size="0.02 0.02 0.02"/></geometry></collision>
  </link>
  <link name="tool">
    <inertial><mass value="0.5"/>
      <inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0" iyz="0"/></inertial>
    <collision><geometry><sphere radius="0.05"/></geometry></collision>
  </link>
  <joint name="j1" type="prismatic">
    <parent link="base"/><child link="slider"/><origin xyz="0.2 0 0"/><axis xyz="1 0 0"/>
    <limit lower="-0.5" upper="0.5" effort="10" velocity="5"/>
  </joint>
  <joint name="j2" type="prismatic">
    <parent link="slider"/><child link="tool"/><origin xyz="0.2 0 0"/><axis xyz="1 0 0"/>
    <limit lower="-0.5" upper="0.5" effort="10" velocity="5"/>
  </joint>
</robot>""",
        encoding="utf-8",
    )
    preset_c = RobotPreset(
        name="pchain",
        display_name="PChain",
        root_dir=tmp_path,
        urdf_path=urdf_chain,
        dof_order=["j1", "j2"],
        ik_map={"hips": "base"},
    )
    rob_c = load_robot(preset_c)
    # At q=0: tool at x=0.40 -> 300 mm clearance from base sphere (r=0.05 each).
    # Set j1=0, j2=-0.35 -> tool at x=0.05 -> 50 mm penetration with base sphere!
    qc = np.zeros((4, 9), dtype=np.float32)
    qc[:, 6] = 1.0
    qc[:, 8] = -0.35
    ev_c = evaluate_retargeted_motion(
        rob_c,
        RetargetedMotion(
            name="pchain_hit",
            joint_q=qc,
            sample_rate=30.0,
            dof_names=("j1", "j2"),
            root_coord_count=7,
        ),
    )
    assert ev_c.eval_self_pair_count >= 1
    assert ev_c.self_pen_max_mm == pytest.approx(50.0, abs=0.5)

    # 3. LAFAN LeftToe / RightToe bone names resolve as source_h2r (ankle+toe).
    hier = Hierarchy.from_parent_names(
        ["Hips", "LeftFoot", "LeftToe", "RightFoot", "RightToe"],
        [None, "Hips", "LeftFoot", "Hips", "RightFoot"],
    )
    pos = np.zeros((10, 5, 3), dtype=np.float32)
    quat = np.tile(np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32), (10, 5, 1))
    src = Motion(name="lafan_test", hierarchy=hier, positions=pos, quaternions=quat, framerate=30.0)
    _mask, src_kind = _resolve_contact_mask(
        n_frames=10,
        fps=30.0,
        foot_z_min=np.zeros((10, 2)),
        ground_z=0.0,
        source_motion=src,
        source_contact=None,
        is_r2r=False,
    )
    assert src_kind == "source_h2r"


def _set_flat_foot_lift(q: np.ndarray, frame: int, side: int, lift_m: float) -> None:
    """Keep the foot box flat while raising it by ``lift_m`` via hip+ankle pitch."""
    phi = math.acos(max(-1.0, min(1.0, 1.0 - lift_m / 0.32)))
    hip_col = 7 + (0 if side == 0 else 2)
    ankle_col = hip_col + 1
    q[frame, hip_col] = phi
    q[frame, ankle_col] = -phi


def _make_source_motion(
    bone_names: list[str],
    parent_names: list[str | None],
    positions: np.ndarray,
    fps: float = 30.0,
) -> Motion:
    n_frames, n_bones, _ = positions.shape
    hier = Hierarchy.from_parent_names(bone_names, parent_names)
    return Motion(
        name="src_motion",
        hierarchy=hier,
        positions=positions.astype(np.float32),
        quaternions=np.tile(
            np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32), (n_frames, n_bones, 1)
        ),
        framerate=fps,
    )


def test_resolve_contact_mask_xsens_aliases_and_existing_sources(mini_biped):
    n = 20
    fps = 30.0
    foot_z_min = np.zeros((n, 2), dtype=np.float64)

    # 1. Xsens H2R (LeftAnkle/RightAnkle + LeftToe/RightToe): right foot lifts on frames 7..14.
    xsens_pos = np.zeros((n, 5, 3), dtype=np.float64)
    xsens_pos[7:15, 3, 2] = 0.15  # RightAnkle
    xsens_pos[7:15, 4, 2] = 0.15  # RightToe
    xsens_motion = _make_source_motion(
        ["Hips", "LeftAnkle", "LeftToe", "RightAnkle", "RightToe"],
        [None, "Hips", "LeftAnkle", "Hips", "RightAnkle"],
        xsens_pos,
        fps=fps,
    )
    mask_xsens, src_xsens = _resolve_contact_mask(
        n_frames=n,
        fps=fps,
        foot_z_min=foot_z_min,
        ground_z=0.0,
        source_motion=xsens_motion,
        source_contact=None,
        is_r2r=False,
    )
    assert src_xsens == "source_h2r"
    assert mask_xsens[:, 0].all()
    assert not mask_xsens[7:15, 1].any()
    assert mask_xsens[:6, 1].all()

    # End-to-end check through evaluate_retargeted_motion with Xsens source motion.
    res_xsens = evaluate_retargeted_motion(
        mini_biped, _wrap(_standing_joint_q(n), fps=fps), source_motion=xsens_motion
    )
    assert res_xsens.contact_source == "source_h2r"
    assert res_xsens.source_contact_foot_frames == int(np.count_nonzero(mask_xsens))
    assert res_xsens.float_rate_5mm == pytest.approx(0.0)
    assert res_xsens.false_attachment_proxy_rate_5mm == pytest.approx(1.0)


def test_source_referenced_float_p95_longest_run_and_false_attachment(mini_biped):
    n = 10
    contact = np.ones((n, 2), dtype=bool)
    q = _standing_joint_q(n, root_z=0.44)

    # 20 valid stance foot-frames:
    # - 10 at 0 mm (frames 0..4, both feet)
    # - 4 at 8 mm (frames 5..6, both feet): >5mm only
    # - 5 at 20 mm (frames 7..8 both feet + frame 9 right): >5mm and >10mm
    # - 1 at 40 mm (frame 9 left): >5mm, >10mm, and >30mm
    for f in (5, 6):
        _set_flat_foot_lift(q, f, 0, 0.008)
        _set_flat_foot_lift(q, f, 1, 0.008)
    for f in (7, 8):
        _set_flat_foot_lift(q, f, 0, 0.020)
        _set_flat_foot_lift(q, f, 1, 0.020)
    _set_flat_foot_lift(q, 9, 0, 0.040)
    _set_flat_foot_lift(q, 9, 1, 0.020)

    res = evaluate_retargeted_motion(mini_biped, _wrap(q), source_contact=contact)
    assert res.source_contact_foot_frames == 20
    assert res.float_rate_5mm == pytest.approx(10.0 / 20.0)
    assert res.float_rate_10mm == pytest.approx(6.0 / 20.0)
    assert res.float_rate_30mm == pytest.approx(1.0 / 20.0)
    assert res.float_rate == pytest.approx(1.0 / 20.0)  # legacy field preserved
    assert res.stance_gap_p95_mm == pytest.approx(21.0, abs=0.1)
    assert res.longest_float_10mm_per_foot == (3, 3)
    assert res.longest_float_10mm_frames == 3
    assert res.false_attachment_proxy_rate_5mm is None
    assert EMREvalResult(**res.to_dict()) == res

    # Asymmetric per-foot longest consecutive float > 10mm + mixed swing false attachment proxy.
    q_asym = _standing_joint_q(8, root_z=0.44)
    c_asym = np.ones((8, 2), dtype=bool)
    # Left foot: float > 10mm on frames 0..1 (run 2), swing on frame 2 (lifted 40 mm),
    c_asym[2, 0] = False
    c_asym[6, 0] = False
    for f in (0, 1, 3, 4, 5):
        _set_flat_foot_lift(q_asym, f, 0, 0.020)
    _set_flat_foot_lift(q_asym, 2, 0, 0.040)
    # Right foot: float > 10mm on frames 1..5 (run 5), all stance.
    for f in (1, 2, 3, 4, 5):
        _set_flat_foot_lift(q_asym, f, 1, 0.020)

    res_asym = evaluate_retargeted_motion(mini_biped, _wrap(q_asym), source_contact=c_asym)
    assert res_asym.source_contact_foot_frames == 14
    assert res_asym.longest_float_10mm_per_foot == (3, 5)
    assert res_asym.longest_float_10mm_frames == 5
    # Two swing foot-frames: frame 2 left (40 mm, clear) and frame 6 left (0 mm, attached).
    assert res_asym.false_attachment_proxy_rate_5mm == pytest.approx(0.5)

    c_left_only = np.zeros((8, 2), dtype=bool)
    c_left_only[:, 0] = c_asym[:, 0]
    res_left = evaluate_retargeted_motion(mini_biped, _wrap(q_asym), source_contact=c_left_only)
    assert res_left.longest_float_10mm_per_foot == (3, None)
    assert res_left.longest_float_10mm_frames == 3

    # Penetration clamps stance gap at 0 mm (while floor penetration still reports 10 mm).
    res_pen = evaluate_retargeted_motion(
        mini_biped,
        _wrap(_standing_joint_q(6, root_z=0.43)),
        source_contact=np.ones((6, 2), dtype=bool),
    )
    assert res_pen.stance_gap_p95_mm == pytest.approx(0.0, abs=1e-4)
    assert res_pen.foot_floor_pen_max_mm == pytest.approx(10.0, abs=0.1)


def test_none_semantics_for_robot_self_and_empty_source_contacts(mini_biped):
    n = 8
    q = _standing_joint_q(n, root_z=0.44)

    res_self = evaluate_retargeted_motion(mini_biped, _wrap(q))
    assert res_self.contact_source == "robot_self"
    assert res_self.source_contact_foot_frames is None
    assert res_self.float_rate_5mm is None
    assert res_self.float_rate_10mm is None
    assert res_self.float_rate_30mm is None
    assert res_self.stance_gap_p95_mm is None
    assert res_self.longest_float_10mm_frames is None
    assert res_self.longest_float_10mm_per_foot is None
    assert res_self.false_attachment_proxy_rate_5mm is None
    assert res_self.same_point_slide_mm is None
    assert res_self.same_point_slide_mps is None
    # Legacy fields remain populated.
    assert res_self.foot_contact_at_2cm == pytest.approx(1.0)
    assert res_self.float_rate == pytest.approx(0.0)

    empty = np.zeros((n, 2), dtype=bool)
    res_empty_low = evaluate_retargeted_motion(mini_biped, _wrap(q), source_contact=empty)
    assert res_empty_low.contact_source == "explicit"
    assert res_empty_low.source_contact_foot_frames == 0
    assert res_empty_low.float_rate_5mm is None
    assert res_empty_low.float_rate_10mm is None
    assert res_empty_low.float_rate_30mm is None
    assert res_empty_low.stance_gap_p95_mm is None
    assert res_empty_low.longest_float_10mm_frames is None
    assert res_empty_low.longest_float_10mm_per_foot is None
    assert res_empty_low.same_point_slide_mm is None
    assert res_empty_low.same_point_slide_mps is None
    assert res_empty_low.false_attachment_proxy_rate_5mm == pytest.approx(1.0)
    # Legacy fields remain 0.0.
    assert res_empty_low.foot_contact_at_2cm == pytest.approx(0.0)
    assert res_empty_low.float_rate == pytest.approx(0.0)

    res_empty_air = evaluate_retargeted_motion(
        mini_biped, _wrap(_standing_joint_q(n, root_z=0.50)), source_contact=empty
    )
    assert res_empty_air.false_attachment_proxy_rate_5mm == pytest.approx(0.0)


def test_same_material_point_slide_translation_rolling(mini_biped):
    fps = 30.0

    # 1. Pure translation masked by both source stance endpoints (t and t+1):
    # lift-off step 3->4 (contact[3]=True, contact[4]=False) is excluded.
    n = 8
    contact = np.zeros((n, 2), dtype=bool)
    contact[:4, :] = True  # only stance pairs 0->1, 1->2, 2->3 are included
    q_slide = _standing_joint_q(n, root_z=0.44)
    q_slide[:4, 0] = np.arange(4, dtype=np.float64) * 0.02  # 20 mm/frame in stance
    # 200 mm/frame starting right at lift-off (3->4) through swing.
    q_slide[4:, 0] = q_slide[3, 0] + np.arange(1, 5, dtype=np.float64) * 0.20
    res_slide = evaluate_retargeted_motion(
        mini_biped, _wrap(q_slide, fps=fps), source_contact=contact
    )
    assert res_slide.same_point_slide_mm == pytest.approx(20.0, abs=0.1)
    assert res_slide.same_point_slide_mps == pytest.approx(0.6, abs=1e-3)

    # Isolated single-frame stance has no (t, t+1) stance pair -> None.
    single_contact = np.zeros((n, 2), dtype=bool)
    single_contact[2, :] = True
    res_single = evaluate_retargeted_motion(
        mini_biped, _wrap(q_slide, fps=fps), source_contact=single_contact
    )
    assert res_single.same_point_slide_mm is None
    assert res_single.same_point_slide_mps is None

    q_float_slide = q_slide.copy()
    q_float_slide[:, 2] = 0.49  # 50 mm float
    res_float_slide = evaluate_retargeted_motion(
        mini_biped, _wrap(q_float_slide, fps=fps), source_contact=contact
    )
    assert res_float_slide.foot_slide_mm == pytest.approx(0.0, abs=1e-4)
    assert res_float_slide.same_point_slide_mm == pytest.approx(20.0, abs=0.1)

    # 2. Pure rigid heel-to-flat roll around grounded heel edge: zero same-point slip,
    # whereas legacy lowest-centroid slide sees ~100 mm apparent shift.
    q_roll = _standing_joint_q(2, root_z=0.44)
    for f, theta in enumerate((-0.20, 0.0)):
        c_th, s_th = math.cos(theta), math.sin(theta)
        q_roll[f, 0] = -0.10 - (-0.10 * c_th - 0.04 * s_th)
        q_roll[f, 2] = 0.40 - (0.10 * s_th - 0.04 * c_th)
        q_roll[f, 7 + 1] = theta  # left_ankle_pitch
        q_roll[f, 7 + 3] = theta  # right_ankle_pitch
    res_roll = evaluate_retargeted_motion(
        mini_biped, _wrap(q_roll, fps=fps), source_contact=np.ones((2, 2), dtype=bool)
    )
    assert res_roll.same_point_slide_mm == pytest.approx(0.0, abs=1e-3)
    assert res_roll.same_point_slide_mps == pytest.approx(0.0, abs=1e-3)
    assert res_roll.foot_slide_mm == pytest.approx(100.0, abs=0.5)


def test_same_material_point_slide_primitive_soles_with_rotation(tmp_path: Path):
    """Primitive soles (sphere, cylinder, capsule) transport the true lowest point at t to t+1."""
    from hhtools.robot.base import RobotPreset
    from hhtools.robot.loader import load_robot

    fps = 30.0
    both_stance = np.ones((2, 2), dtype=bool)
    dofs = ("left_ankle_pitch", "right_ankle_pitch")

    def _load_prim_biped(name: str, foot_collision_xml: str):
        feet_xml = "".join(
            f'<link name="{s}_foot_link"><inertial><origin xyz="0 0 -0.02"/><mass value="1.0"/>'
            '<inertia ixx="0.005" ixy="0" ixz="0" iyy="0.005" iyz="0" izz="0.005"/></inertial>'
            f"<collision>{foot_collision_xml}</collision></link>"
            f'<joint name="{s}_ankle_pitch" type="revolute">'
            f'<parent link="pelvis"/><child link="{s}_foot_link"/>'
            f'<origin xyz="0 {y} -0.32"/><axis xyz="0 1 0"/>'
            '<limit lower="-1.5" upper="1.5" effort="30" velocity="10"/></joint>'
            for s, y in (("left", "0.10"), ("right", "-0.10"))
        )
        urdf_path = tmp_path / f"{name}.urdf"
        urdf_path.write_text(
            f'<?xml version="1.0"?><robot name="{name}">'
            '<link name="pelvis"><inertial><origin xyz="0 0 0"/><mass value="5.0"/>'
            '<inertia ixx="0.05" ixy="0" ixz="0" iyy="0.05" iyz="0" izz="0.05"/></inertial>'
            '<collision><origin xyz="0 0 0"/><geometry><box size="0.16 0.24 0.16"/></geometry>'
            f"</collision></link>{feet_xml}</robot>",
            encoding="utf-8",
        )
        feet = {"left_contact_link": "left_foot_link", "right_contact_link": "right_foot_link"}
        return load_robot(
            RobotPreset(
                name=name, display_name=name, root_dir=tmp_path, urdf_path=urdf_path,
                dof_order=list(dofs), ik_map={"hips": "pelvis"}, feet=feet,
            )
        )

    def _eval(rob, root_z: float, th0: float, th1: float, dx1: float = 0.0) -> EMREvalResult:
        q = np.zeros((2, 9), dtype=np.float32)
        q[:, 2], q[:, 6], q[1, 0], q[0, 7:9], q[1, 7:9] = root_z, 1.0, dx1, th0, th1
        rm = RetargetedMotion(name="prim_clip", joint_q=q, sample_rate=fps, dof_names=dofs)
        return evaluate_retargeted_motion(rob, rm, source_contact=both_stance)

    def _has_geom(rob, gtype: int) -> bool:
        m = rob.mujoco_model
        return m is not None and any(int(t) == int(gtype) for t in m.geom_type)

    # 1. Sphere sole (r=0.05 m centered at foot origin): spinning in place around +Y leaves
    # center fixed (0 mm) while the frame-t bottom surface point slips by r * sin(0.2).
    sph_xml = '<origin xyz="0 0 0"/><geometry><sphere radius="0.05"/></geometry>'
    rob_sph = _load_prim_biped("sph", sph_xml)
    spin_mm = 50.0 * math.sin(0.2)
    res_sph = _eval(rob_sph, 0.37, 0.0, 0.2)
    assert _has_geom(rob_sph, mujoco.mjtGeom.mjGEOM_SPHERE)
    assert res_sph.foot_slide_mm == pytest.approx(0.0, abs=1e-4)
    assert res_sph.same_point_slide_mm == pytest.approx(spin_mm, abs=1e-2)
    assert res_sph.same_point_slide_mps == pytest.approx(spin_mm * 1e-3 * fps, abs=1e-3)
    res_roll = _eval(rob_sph, 0.37, 0.0, 0.2, dx1=0.05 * math.sin(0.2))
    assert res_roll.same_point_slide_mm == pytest.approx(0.0, abs=1e-2)
    assert res_roll.foot_slide_mm == pytest.approx(spin_mm, abs=0.05)

    # 2. Cylinder sole with local offset (0.03, 0, -0.02) and local rotation rpy=(0, pi/2, 0)
    # so cylinder axis lies along body +X (r=0.04, half_len=0.08): rim q_body=(-0.05, 0, -0.06).
    rob_cyl = _load_prim_biped(
        "cyl",
        f'<origin xyz="0.03 0 -0.02" rpy="0 {math.pi / 2:.16f} 0"/>'
        '<geometry><cylinder radius="0.04" length="0.16"/></geometry>',
    )
    c2, s2, c3, s3 = math.cos(0.2), math.sin(0.2), math.cos(0.3), math.sin(0.3)
    dx_cyl = (-0.05 * c2 - 0.06 * s2) - (-0.05 * c3 + 0.06 * s3)
    res_cyl = _eval(rob_cyl, 0.40, -0.3, 0.2)
    assert _has_geom(rob_cyl, mujoco.mjtGeom.mjGEOM_CYLINDER)
    assert res_cyl.same_point_slide_mm == pytest.approx(abs(dx_cyl) * 1e3, abs=1e-2)
    assert res_cyl.same_point_slide_mps == pytest.approx(abs(dx_cyl) * fps, abs=1e-3)

    # 3. Capsule sole (mjGEOM_CAPSULE) with same local offset + local +pi/2 Y rotation:
    # hemispherical endcap shifts lowest point straight down by r in world Z at t=0.
    s = math.sqrt(0.5)
    cap_feet = "".join(
        f'<body name="{side}_foot_link" pos="0 {y} -0.32">'
        f'<joint name="{side}_ankle_pitch" type="hinge" axis="0 1 0"/>'
        '<inertial pos="0 0 -0.02" mass="1.0" diaginertia="0.005 0.005 0.005"/>'
        f'<geom type="capsule" pos="0.03 0 -0.02" quat="{s:.16f} 0 {s:.16f} 0" size="0.04 0.08"/>'
        "</body>"
        for side, y in (("left", "0.10"), ("right", "-0.10"))
    )
    rob_sph.mujoco_model = mujoco.MjModel.from_xml_string(
        '<mujoco model="cap_biped"><compiler angle="radian"/><worldbody>'
        '<body name="pelvis" pos="0 0 0"><freejoint name="root"/>'
        '<inertial pos="0 0 0" mass="5.0" diaginertia="0.05 0.05 0.05"/>'
        f'<geom type="box" size="0.08 0.12 0.08"/>{cap_feet}</body></worldbody></mujoco>'
    )
    assert _has_geom(rob_sph, mujoco.mjtGeom.mjGEOM_CAPSULE)
    dx_cap = (-0.05 * c2 - 0.02 * s2 - 0.04 * math.sin(0.5)) - (-0.05 * c3 + 0.02 * s3)
    res_cap = _eval(rob_sph, 0.40, -0.3, 0.2)
    assert res_cap.same_point_slide_mm == pytest.approx(abs(dx_cap) * 1e3, abs=1e-2)
    res_cap_roll = _eval(rob_sph, 0.40, -0.3, 0.2, dx1=-dx_cap)
    assert res_cap_roll.same_point_slide_mm == pytest.approx(0.0, abs=1e-2)


def test_pareto_gate_paired_jerk_guard_unpaired_and_duplicates():
    """Paired per-(robot, clip) jerk guard catches masked regressions without arbitrary epsilon."""

    def _row(robot: str, clip: str, jerk: float, *, improved: bool = False) -> EMREvalResult:
        return EMREvalResult(
            clip_name=clip, robot_name=robot, num_frames=100, fps=30.0,
            contact_source="source_h2r", raw_targets_provided=True,
            floor_pen_rate_2mm=0.02 if improved else 0.20,
            self_pen_rate_10mm=0.02 if improved else 0.10,
            foot_slide_mm=4.0 if improved else 10.0, float_rate=0.05 if improved else 0.15,
            mpjpe_mm=30.0, g_mpjpe_mm=40.0, joint_jerk=jerk, steady_fps=200.0,
        )

    # 1. Masked regression: dance dominates aggregate P95 (delta_p95 == 0) while fall clips
    # regress +9.0% / +9.5%. Negligible noise on near-zero stand baseline passes.
    suite = (
        ("g1", "dance", 7200.0, 7200.0), ("rp1", "dance", 7400.0, 7400.0),
        ("g1", "fall", 3550.0, 3870.0), ("rp1", "fall", 3457.0, 3786.0),
        ("g1", "walk", 500.0, 500.0), ("g1", "stand", 0.0, 1e-8),
    )
    gate_masked = check_pareto_gate(
        [_row(r, c, bj) for r, c, bj, _ in suite],
        [_row(r, c, cj, improved=True) for r, c, _, cj in suite],
    )
    assert gate_masked.summaries["joint_jerk"].delta_p95 == pytest.approx(0.0)
    assert gate_masked.passed is False
    assert any("g1:fall" in msg and "joint_jerk" in msg for msg in gate_masked.regressions)
    assert any("rp1:fall" in msg and "joint_jerk" in msg for msg in gate_masked.regressions)
    assert not any("g1:stand" in msg for msg in gate_masked.regressions)

    # 2. Moderate/low baselines: 9% regressions (e.g. 500 -> 545 rad/s^3, delta 45 < 50)
    # and 0 -> 0.05 rad/s^3 must fail; +4%, 0 -> 1e-7, and explicit 10% override pass.
    for b_jerk, c_jerk in ((500.0, 545.0), (10.0, 10.9), (0.0, 0.05)):
        gate_reg = check_pareto_gate(
            [_row("rp1", "clip", b_jerk)], [_row("rp1", "clip", c_jerk, improved=True)]
        )
        assert gate_reg.passed is False
        assert any("rp1:clip" in msg and "joint_jerk" in msg for msg in gate_reg.regressions)
    assert check_pareto_gate(
        [_row("rp1", "walk", 500.0), _row("rp1", "stand", 0.0)],
        [_row("rp1", "walk", 520.0, improved=True), _row("rp1", "stand", 1e-7, improved=True)],
    ).passed is True
    assert check_pareto_gate(
        [_row("rp1", "walk", 500.0)], [_row("rp1", "walk", 545.0, improved=True)],
        p95_rel_tols={"joint_jerk": 0.10},
    ).passed is True

    # 3. Respect unpaired clips and arbitrary ordering.
    base_two = [_row("g1", "dance", 7200.0), _row("g1", "walk", 500.0)]
    cand_extra = [
        _row("g1", "walk", 500.0, improved=True),
        _row("rp1", "extra_unpaired", 50000.0, improved=True),
        _row("g1", "dance", 7200.0, improved=True),
    ]
    assert check_pareto_gate(base_two, cand_extra).passed is True
    gate_missing = check_pareto_gate(base_two, [_row("g1", "dance", 7200.0, improved=True)])
    assert gate_missing.passed is False
    assert not gate_missing.regressions
    assert any("missing baseline clip g1:walk" in msg for msg in gate_missing.hard_failures)

    # 4. Duplicate (robot_name, clip_name) keys raise ValueError deterministically in any order.
    w500, w600 = _row("g1", "walk", 500.0), _row("g1", "walk", 600.0)
    c500, c900 = _row("g1", "walk", 500.0, improved=True), _row("g1", "walk", 900.0, improved=True)
    for b_in, c_in in (([w500, w600], [c500]), ([w500], [c500, c900]), ([w500], [c900, c500])):
        with pytest.raises(ValueError, match="duplicate"):
            check_pareto_gate(b_in, c_in)
