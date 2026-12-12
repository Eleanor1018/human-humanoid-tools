"""Focused tests for EMR Stage 7E support-contact integration in FraxScenePipeline."""

from __future__ import annotations

import dataclasses
import sys
import types
from collections.abc import Mapping

import numpy as np
import pytest

pytest.importorskip("frax")
pytest.importorskip("elastiqp")

# isort: off
from frax_toy_robot import write_toy_robot  # noqa: E402

from hhtools.retarget.frax_backend import scene_pipeline as sp  # noqa: E402
from hhtools.retarget.frax_backend.scene_pipeline import (  # noqa: E402
    _SCENE_SOLVER_CACHE,
    FraxSceneConfig,
    FraxScenePipeline,
    _support_contact_guard_gaps,
    _terrain_stance_mask,
)
import jax  # noqa: E402
import jax.numpy as jnp  # noqa: E402
from frax.ik import DEFAULT_PENALTY, InequalityConstraint  # noqa: E402
from frax.utils.spatial_utils import point_jacobians  # noqa: E402

from hhtools.core.scene import SceneObject, TerrainHeightfield  # noqa: E402
from hhtools.retarget.calibration import RobotRetargetCalibration, save_calibration  # noqa: E402
from hhtools.retarget.frax_backend.config import FraxConfig, frax_config_for_preset  # noqa: E402
from hhtools.retarget.frax_backend.smoother import gate_and_project_violated_windows  # noqa: E402
from hhtools.retarget.frax_backend.terrain import build_terrain_grid  # noqa: E402

# isort: on

FLOOR = 0.2
DX = 0.05

_FAKE_SUPPORT_RECORDS: list[dict] = []


@jax.tree_util.register_static
class _FakeSupportContactConstraint(InequalityConstraint):
    """Minimal JAX-compatible SupportContactConstraint test double validating ref contracts."""

    def __init__(
        self,
        robot,
        feet_support,
        *,
        side_indices=None,
        gain: float = 10.0,
        floor_z: float = 0.0,
        terrain: bool = False,
        penalty: float = DEFAULT_PENALTY,
        band: float = 0.002,
        dt: float | None = None,
        gain_dt_cap: float = 0.8,
        steps_per_frame: int = 1,
    ) -> None:
        self.robot = robot
        self.feet_support = tuple(
            (
                np.asarray(j, dtype=np.int64).reshape(-1),
                np.asarray(p, dtype=np.float64).reshape(-1, 3),
            )
            for j, p in feet_support
        )
        self.n_feet = len(self.feet_support)
        self.side_indices = (
            tuple(range(self.n_feet))
            if side_indices is None
            else tuple(int(s) for s in side_indices)
        )
        self.joint_idx = np.concatenate([j for j, _ in self.feet_support]).astype(np.int64)
        self.points = np.vstack([p for _, p in self.feet_support]).astype(np.float64)
        slices = []
        off = 0
        for j, _ in self.feet_support:
            slices.append((off, off + len(j)))
            off += len(j)
        self.slices = tuple(slices)
        self.gain = float(gain)
        self.floor_z = float(floor_z)
        self.terrain = bool(terrain)
        self.penalty = float(penalty)
        self.band = float(band)
        self.dt = dt
        self.gain_dt_cap = gain_dt_cap
        self.steps_per_frame = steps_per_frame
        self.num_rows = int(len(self.joint_idx) + self.n_feet)
        self.traced_refs: list[dict[str, tuple[int, ...]]] = []
        _FAKE_SUPPORT_RECORDS.append(
            {
                "instance": self,
                "side_indices": self.side_indices,
                "gain": self.gain,
                "floor_z": self.floor_z,
                "terrain": self.terrain,
                "counts": tuple(len(j) for j, _ in self.feet_support),
            }
        )

    def rows(self, q, ref):
        assert isinstance(ref, Mapping)
        assert "support_mode" in ref
        assert "contact_w" in ref
        assert "plant_w" in ref
        mode = jnp.asarray(ref["support_mode"])
        cw = jnp.asarray(ref["contact_w"], dtype=q.dtype)
        pw = jnp.asarray(ref["plant_w"], dtype=q.dtype)
        assert mode.ndim == 1 and mode.shape[0] == self.n_feet
        assert cw.shape == (self.n_feet,)
        assert pw.shape == (self.n_feet,)
        info: dict[str, tuple[int, ...]] = {
            "support_mode": tuple(mode.shape),
            "contact_w": tuple(cw.shape),
            "plant_w": tuple(pw.shape),
        }
        if self.terrain:
            assert "terrain" in ref
            info["terrain"] = tuple(jnp.asarray(ref["terrain"]["heights"]).shape)
        if "sole_target_normal" in ref:
            sn = jnp.asarray(ref["sole_target_normal"], dtype=q.dtype)
            assert sn.shape == (self.n_feet, 3)
            info["sole_target_normal"] = tuple(sn.shape)
        self.traced_refs.append(info)

        tfs_all = self.robot.joint_to_world_transforms(q)
        jv, jw = self.robot._joint_jacobians(tfs_all)
        tfs = tfs_all[self.joint_idx]
        r = jnp.einsum("kab,kb->ka", tfs[:, :3, :3], self.points)
        world_pts = tfs[:, :3, 3] + r
        jac = point_jacobians(jv[self.joint_idx], jw[self.joint_idx], r)

        if self.terrain:
            terr = ref["terrain"]
            heights = jnp.asarray(terr["heights"], dtype=q.dtype)
            origin = jnp.asarray(terr["origin"], dtype=q.dtype)
            inv_dx = jnp.asarray(terr["inv_dx"], dtype=q.dtype)
            base_floor = jnp.asarray(terr["floor_z"], dtype=q.dtype)
            f_xy = (world_pts[:, :2] - origin[None, :]) * inv_dx
            shape = jnp.asarray(heights.shape)
            on_grid = jnp.all((f_xy >= -0.5) & (f_xy <= shape - 0.5), axis=-1)
            idx_xy = jnp.clip(jnp.round(f_xy), 0, shape - 1).astype(jnp.int32)
            z_sup = jnp.where(on_grid, heights[idx_xy[:, 0], idx_xy[:, 1]], base_floor)
        else:
            z_sup = jnp.zeros_like(world_pts[:, 2])

        d = world_pts[:, 2] - z_sup - self.floor_z
        g_lo = -jac[:, 2, :]
        h_lo = self.gain * d

        g_hi_list = []
        h_hi_list = []
        for f, (s0, s1) in enumerate(self.slices):
            col = self.side_indices[f]
            d_f = d[s0:s1]
            d_min = jnp.min(d_f)
            p_k = jax.nn.softmax(-(d_f - d_min) / 0.003)
            j_z = jnp.einsum("k,kv->v", p_k, jac[s0:s1, 2, :])[None, :]
            active = (mode[col] != 0) & (pw[col] > 0.0)
            h_u = jnp.where(active, self.gain * (self.band - d_min), 1e3)
            g_hi_list.append(j_z)
            h_hi_list.append(jnp.asarray([h_u], dtype=q.dtype))

        return jnp.concatenate([g_lo, *g_hi_list], axis=0), jnp.concatenate(
            [h_lo, *h_hi_list], axis=0
        )


def _with_contact_mode(cfg: FraxConfig, mode: str) -> FraxConfig:
    return (
        cfg.with_overrides(profile="emr", contact_mode=mode)
        if mode != "off"
        else cfg.with_overrides(contact_mode="off")
    )


@pytest.fixture(scope="module")
def toy(tmp_path_factory):
    return write_toy_robot(tmp_path_factory.mktemp("robots") / "toy")


@pytest.fixture(scope="module")
def calibration(toy) -> str:
    path = toy.preset.root_dir / "retarget_calibration_smpl.yaml"
    save_calibration(
        RobotRetargetCalibration(
            robot=toy.preset.name,
            reference="smpl",
            calibrated_joint_q={name: 0.0 for name in toy.dof_names()},
            notes="7E support scene fixture",
        ),
        path,
    )
    return str(path)


@pytest.fixture
def fake_support(monkeypatch):
    """Install the fake .support module and evict any solvers cached during the test."""
    _FAKE_SUPPORT_RECORDS.clear()
    before_keys = set(_SCENE_SOLVER_CACHE.keys())
    mod = types.ModuleType("hhtools.retarget.frax_backend.support")
    mod.SupportContactConstraint = _FakeSupportContactConstraint  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "hhtools.retarget.frax_backend.support", mod)
    try:
        yield _FAKE_SUPPORT_RECORDS
    finally:
        for k in list(_SCENE_SOLVER_CACHE.keys()):
            if k not in before_keys:
                _SCENE_SOLVER_CACHE.pop(k, None)
        _FAKE_SUPPORT_RECORDS.clear()


def _flat_terrain(nx: int = 40, ny: int = 40) -> TerrainHeightfield:
    hf = np.full((nx, ny), FLOOR, np.float32)
    return TerrainHeightfield(
        hf=hf,
        hf_maxmin=np.stack([hf, hf], axis=-1),
        min_point=np.array([-1.0, -1.0], np.float32),
        dx=DX,
    )


def _one_leg_stance_motion(base_motion, *, frames: int = 16, terrain: bool = True):
    """Left foot planted on FLOOR; right foot held cleanly airborne (+0.25 m)."""
    pos = np.repeat(base_motion.positions[:1], frames, axis=0).copy()
    names = list(base_motion.hierarchy.bone_names)
    pos[:, names.index("right_ankle"), 2] += 0.25
    pos[:, names.index("right_knee"), 2] += 0.12
    quat = np.repeat(base_motion.quaternions[:1], frames, axis=0)
    return dataclasses.replace(
        base_motion,
        positions=pos,
        quaternions=quat,
        terrain=_flat_terrain() if terrain else None,
        objects=[],
    )


def _flat_object_motion(base_motion, *, frames: int = 12):
    """Flat standing motion with a rigid carry box positioned between the wrists."""
    pos = np.repeat(base_motion.positions[:1], frames, axis=0).copy()
    names = list(base_motion.hierarchy.bone_names)
    pos[:, names.index("left_wrist")] = np.array([0.30, 0.13, 1.00], dtype=np.float32)
    pos[:, names.index("right_wrist")] = np.array([0.30, -0.13, 1.00], dtype=np.float32)
    quat = np.repeat(base_motion.quaternions[:1], frames, axis=0)
    box = SceneObject(
        name="carry_box",
        positions=np.tile(np.array([[0.30, 0.0, 1.00]], dtype=np.float32), (frames, 1)),
        quaternions=np.tile(np.array([[0.0, 0.0, 0.0, 1.0]], dtype=np.float32), (frames, 1)),
        extents=np.array([0.24, 0.24, 0.24], dtype=np.float32),
    )
    return dataclasses.replace(
        base_motion,
        positions=pos,
        quaternions=quat,
        terrain=None,
        objects=[box],
    )


def _pipeline(toy, motion, calibration, *, frax: FraxConfig, **scene) -> FraxScenePipeline:
    return FraxScenePipeline.from_calibration(
        toy,
        motion,
        calibration,
        frax_config=frax,
        scene_config=FraxSceneConfig(**scene),
    )


# --- mode & sole-proxy rejection ------------------------------------------------------------


def test_contact_mode_rejects_hierarchical_and_incompatible_modes(
    toy, calibration, synthetic_terrain_motion
) -> None:
    base_cfg = frax_config_for_preset(toy.preset)
    motion = _one_leg_stance_motion(synthetic_terrain_motion, frames=6)

    with pytest.raises(ValueError, match="hierarchical"):
        _pipeline(
            toy,
            motion,
            calibration,
            frax=_with_contact_mode(base_cfg, "hierarchical"),
            foot_anti_slip_mode="no_slip",
        )

    with pytest.raises(ValueError, match="contact_mode must be one of"):
        _pipeline(
            toy,
            motion,
            calibration,
            frax=_with_contact_mode(base_cfg, "bogus"),
            foot_anti_slip_mode="no_slip",
        )

    for bad_anti_slip in ("stick", "none"):
        with pytest.raises(ValueError, match="foot_anti_slip_mode='no_slip'"):
            _pipeline(
                toy,
                motion,
                calibration,
                frax=_with_contact_mode(base_cfg, "support"),
                foot_anti_slip_mode=bad_anti_slip,
            )

    # An explicit legacy anti-slip task overrides only the inherited default.
    custom = _pipeline(toy, motion, calibration, frax=base_cfg, foot_anti_slip_mode="stick")
    assert custom.frax_config.contact_mode == "off"
    assert base_cfg.contact_mode == "support"

    # Off path remains accepted across all anti-slip modes.
    pipe_off = _pipeline(
        toy,
        motion,
        calibration,
        frax=_with_contact_mode(base_cfg, "off"),
        foot_anti_slip_mode="stick",
    )
    assert pipe_off.scene_config.foot_anti_slip_mode == "stick"


def test_support_mode_rejects_missing_sole_proxies_and_no_feet(
    toy, calibration, synthetic_terrain_motion, monkeypatch
) -> None:
    base_cfg = frax_config_for_preset(toy.preset)
    motion = _one_leg_stance_motion(synthetic_terrain_motion, frames=6)
    pipe = _pipeline(
        toy,
        motion,
        calibration,
        frax=_with_contact_mode(base_cfg, "support"),
        foot_anti_slip_mode="no_slip",
    )

    # Missing sole proxies for all feet must fail rather than falling back to ankle-as-sole.
    monkeypatch.setattr(sp, "foot_sole_edge_points", lambda *a, **kw: [])
    with pytest.raises(ValueError, match="real sole proxies"):
        pipe.run(motion)

    implicit = _pipeline(
        toy, motion, calibration, frax=base_cfg, foot_anti_slip_mode="no_slip"
    )
    fallback = implicit.run(motion)
    assert fallback.meta["frax"]["contact_mode"] == "off"
    assert implicit.frax_config.contact_mode == "support"  # scoped to the clip

    # Missing sole proxies for one foot must also fail.
    monkeypatch.undo()
    orig_sole_fn = sp.foot_sole_edge_points
    monkeypatch.setattr(
        sp,
        "foot_sole_edge_points",
        lambda mj_model, bodies, **kw: [
            pt for pt in orig_sole_fn(mj_model, bodies, **kw) if "right" not in pt.body_name
        ],
    )
    with pytest.raises(ValueError, match="right_foot_link"):
        pipe.run(motion)

    # No resolved foot points must fail rather than silently disabling support.
    monkeypatch.setattr(sp, "resolve_foot_mpc_points", lambda points, p_cnt: (None, None))
    with pytest.raises(ValueError, match="no foot points"):
        pipe.run(motion)


# --- strict _terrain_stance_mask ------------------------------------------------------------


def test_strict_terrain_stance_mask_disallows_below_offgrid_and_risers() -> None:
    # Build a terrain with:
    # - flat floor z=0 for x < 0.30
    # - raised flat platform z=0.25 for x in [0.30, 0.80]
    # - 1-cell narrow wall z=0.25 at x = -0.50
    dx = 0.05
    nx, ny = 40, 20
    xs = -1.0 + dx * np.arange(nx)
    hf = np.zeros((nx, ny), dtype=np.float64)
    hf[(xs >= 0.30) & (xs <= 0.80), :] = 0.25
    hf[np.argmin(np.abs(xs - (-0.50))), :] = 0.25
    grid = build_terrain_grid(hf, (-1.0, -0.5), dx, floor_z=0.0, shape_bucket=1)
    bounds = (np.array([-1.0, -0.5]), (nx, ny), dx)
    rest_h = np.array([0.06, 0.06], dtype=np.float64)
    T = 6

    def _eval(left_xyz, right_xyz, *, strict: bool, use_grid: bool = True):
        pts = np.zeros((T, 2, 3), dtype=np.float64)
        pts[:, 0, :] = left_xyz
        pts[:, 1, :] = right_xyz
        return _terrain_stance_mask(
            pts,
            30.0,
            grid if use_grid else None,
            rest_h,
            velocity_threshold=0.01,
            strict_support=strict,
            valid_bounds=bounds if (strict and use_grid) else None,
        )

    # 1. Distinct stance columns: left standing on floor (True), right on platform (True).
    m_both = _eval((0.0, 0.0, 0.06), (0.50, 0.0, 0.31), strict=True)
    assert m_both[:, 0].all() and m_both[:, 1].all()

    # 2. Source well below terrain (dz = -0.20 m): rejected in strict mode, accepted in legacy.
    m_below_legacy = _eval((0.50, 0.0, 0.11), (0.0, 0.0, 0.06), strict=False)
    m_below_strict = _eval((0.50, 0.0, 0.11), (0.0, 0.0, 0.06), strict=True)
    assert m_below_legacy[:, 0].all()
    assert not m_below_strict[:, 0].any()
    assert m_below_strict[:, 1].all()

    # 3. Source well below flat floor (grid=None, dz = -0.20 m): rejected in strict mode.
    m_flat_below = _eval((0.0, 0.0, -0.14), (0.0, 0.0, 0.06), strict=True, use_grid=False)
    assert not m_flat_below[:, 0].any() and m_flat_below[:, 1].all()

    # 4. Off-grid foot: rejected in strict mode (both outside padded grid and in pad_cells).
    m_off_strict = _eval((-2.0, 0.0, 0.06), (-1.05, 0.0, 0.06), strict=True)
    assert not m_off_strict.any()

    # 5. Hovering beside a riser (center_z=0.0 at x=0.25, sole_z=0.25 next to x=0.30 step):
    # legacy patch_z falsely attaches, strict support rejects.
    m_riser_legacy = _eval((0.25, 0.0, 0.31), (0.0, 0.0, 0.06), strict=False)
    m_riser_strict = _eval((0.25, 0.0, 0.31), (0.0, 0.0, 0.06), strict=True)
    assert m_riser_legacy[:, 0].all()
    assert not m_riser_strict[:, 0].any() and m_riser_strict[:, 1].all()

    # 6. Isolated 1-cell narrow wall/riser: rejected in strict mode.
    m_wall = _eval((-0.50, 0.0, 0.31), (0.0, 0.0, 0.06), strict=True)
    assert not m_wall[:, 0].any() and m_wall[:, 1].all()

    # 7. Fine-grid 65-deg steep riser rejected, while walkable 15-deg ramp is accepted.
    dx_f = 0.01
    ix = np.arange(30, dtype=np.float64)[:, None]
    hf_steep = np.broadcast_to(ix * dx_f * np.tan(np.deg2rad(65.0)), (30, 10))
    hf_ramp = np.broadcast_to(ix * dx_f * np.tan(np.deg2rad(15.0)), (30, 10))
    g_steep = build_terrain_grid(hf_steep, (0.0, 0.0), dx_f, floor_z=0.0, shape_bucket=1)
    g_ramp = build_terrain_grid(hf_ramp, (0.0, 0.0), dx_f, floor_z=0.0, shape_bucket=1)
    pts_s = np.tile(np.array([[[0.15, 0.05, hf_steep[15, 5] + 0.06]]]), (T, 1, 1))
    pts_r = np.tile(np.array([[[0.15, 0.05, hf_ramp[15, 5] + 0.06]]]), (T, 1, 1))
    assert not _terrain_stance_mask(
        pts_s, 30.0, g_steep, np.array([0.06]), velocity_threshold=0.01, strict_support=True
    ).any()
    assert _terrain_stance_mask(
        pts_r, 30.0, g_ramp, np.array([0.06]), velocity_threshold=0.01, strict_support=True
    ).all()


# --- smoother acceptance guard --------------------------------------------------------------


def test_support_contact_guard_gaps_protects_contact_and_respects_margin() -> None:
    T = 10
    margin = 0.015
    grid = build_terrain_grid(np.zeros((10, 10)), (-0.5, -0.5), 0.1, floor_z=0.0, shape_bucket=1)
    slices = ((0, 2), (2, 4))
    # Foot 0 in stance, foot 1 in swing.
    stance = np.zeros((T, 2), dtype=bool)
    stance[:, 0] = True

    base_pts = np.zeros((T, 4, 3), dtype=np.float64)
    base_pts[:, 0, :] = [0.0, 0.1, margin]
    base_pts[:, 1, :] = [0.1, 0.1, margin]
    base_pts[:, 2, :] = [0.0, -0.1, margin + 0.10]
    base_pts[:, 3, :] = [0.1, -0.1, margin + 0.10]

    g_base = _support_contact_guard_gaps(
        base_pts, slices, stance, 30.0, grid=grid, surface_margin=margin, band_m=0.002
    )
    assert np.all(g_base >= -1e-9)

    # Lifting swing foot (foot 1) by +5 cm must NOT create any violation.
    lift_swing = base_pts.copy()
    lift_swing[:, 2:4, 2] += 0.05
    g_swing = _support_contact_guard_gaps(
        lift_swing, slices, stance, 30.0, grid=grid, surface_margin=margin, band_m=0.002
    )
    assert np.all(g_swing >= -1e-9)

    # Lifting stance foot (foot 0) by +8 mm above H + margin must trigger a negative upper gap.
    lift_stance = base_pts.copy()
    lift_stance[4:7, 0:2, 2] += 0.008
    g_lift = _support_contact_guard_gaps(
        lift_stance, slices, stance, 30.0, grid=grid, surface_margin=margin, band_m=0.002
    )
    assert (g_lift[4:7, 4] < -0.005).all()  # upper gap column for foot 0

    # Sliding stance foot horizontally by 10 mm on one frame triggers tangential slip violation.
    slide_stance = base_pts.copy()
    slide_stance[5:, 0:2, 0] += 0.010
    g_slide = _support_contact_guard_gaps(
        slide_stance, slices, stance, 30.0, grid=grid, surface_margin=margin, band_m=0.002
    )
    assert g_slide[5, 6] < 0.0 and g_slide[4, 8] < 0.0  # s_in[5, 0] and s_out[4, 0]

    # Gate retracts a smoothed trajectory that lifts the stance foot.
    q_pre = np.zeros((T, 8), dtype=np.float32)
    q_pre[:, 6] = 1.0  # identity quat xyzw
    q_sm = q_pre.copy()
    q_sm[4:7, 2] = 0.012  # synthetic smoother lift on stance frames

    def _gap_fn(jq):
        pts = base_pts.copy()
        pts[:, 0:2, 2] += jq[:, 2:3]
        return _support_contact_guard_gaps(
            pts, slices, stance, 30.0, grid=grid, surface_margin=margin, band_m=0.002
        )

    res = gate_and_project_violated_windows(q_pre, q_sm, _gap_fn, project_fn=None)
    assert res.violated_frames_before == 3
    assert res.violated_frames_after == 0
    assert float(np.max(res.joint_q[4:7, 2])) <= 0.0022


# --- end-to-end terrain, projector, cache, telemetry ----------------------------------------


def test_terrain_support_mode_wiring_margin_projector_cache_and_telemetry(
    toy, calibration, synthetic_terrain_motion, fake_support, monkeypatch
) -> None:
    base_cfg = frax_config_for_preset(toy.preset)
    support_cfg = _with_contact_mode(base_cfg, "support")
    motion = _one_leg_stance_motion(synthetic_terrain_motion, frames=16, terrain=True)
    margin = 0.015
    pipe = _pipeline(
        toy,
        motion,
        calibration,
        frax=support_cfg,
        foot_anti_slip_mode="no_slip",
        terrain_margin=margin,
        sole_normal_weight=0.0,
        post_smoother=True,
        smoother_cbf_project=True,
    )

    res1 = pipe.run(motion)
    assert np.isfinite(res1.joint_q).all()
    assert len(fake_support) == 1
    rec = fake_support[0]
    assert rec["side_indices"] == (0, 1)
    assert rec["terrain"] is True
    assert rec["floor_z"] == pytest.approx(margin)
    assert rec["gain"] > 0.0
    assert all(c >= 4 for c in rec["counts"])  # real multi-point sole proxies, never 1-pt ankle
    assert any("sole_target_normal" in tr and "terrain" in tr for tr in rec["instance"].traced_refs)

    frax_meta = res1.meta["frax"]
    assert frax_meta["contact_mode"] == "support"
    assert "support_contact" in frax_meta["constraints"]
    sc_meta = frax_meta["support_contact"]
    assert sc_meta["active"] is True
    assert sc_meta["surface"] == "terrain"
    assert sc_meta["floor_z_margin_m"] == pytest.approx(margin)
    assert sc_meta["has_sole_target_normal"] is True
    assert sc_meta["stance_frames_per_foot"] == [16, 0]
    assert sc_meta["smoother_guarded"] is True
    assert frax_meta["smoother"]["support_contact_guarded"] is True

    # Cache hit on second run with identical shapes: no rebuild and zero compile time.
    res2 = pipe.run(motion)
    assert res2.meta["frax"]["compile_s"] == 0.0
    assert len(fake_support) == 1

    # Force smoother to lift the stance foot by 3 cm -> guard + projector must catch and hold it.
    traces_before_proj = len(rec["instance"].traced_refs)

    def _lift_smoother(pre_sm, fps, **kw):
        lifted = pre_sm.copy()
        lifted[4:10, 2] += np.float32(0.03)
        return lifted, 1, 1

    monkeypatch.setattr(sp, "smooth_trajectory_banded", _lift_smoother)
    res_proj = pipe.run(motion)
    sm = res_proj.meta["frax"]["smoother"]
    assert sm["support_contact_guarded"] is True
    assert sm["violated_frames_before"] >= 6
    assert sm["projected_windows"] >= 1
    assert sm["violated_frames_after"] == 0
    # Projector traced SupportContactConstraint with terrain, support_mode, plant/contact_w, normal.
    assert len(rec["instance"].traced_refs) > traces_before_proj
    assert "sole_target_normal" in rec["instance"].traced_refs[-1]
    assert res_proj.meta["frax"]["support_contact"]["final_stance_p95_clearance_m"] < 0.005


# --- flat object scene ----------------------------------------------------------------------


def test_flat_object_support_mode_keeps_objects_and_hand_targets(
    toy, calibration, synthetic_terrain_motion, fake_support, monkeypatch
) -> None:
    # MuJoCo fuses the fixed hand boxes into the forearms at z = -0.22 m.
    def hand_points(*args, **kwargs):
        return [
            sp.RobotMpcPoint(f"{side}_forearm_link", np.array([0.03, 0.0, -0.22]))
            for side in ("left", "right")
        ]

    monkeypatch.setattr(sp, "hand_surface_points", hand_points)
    base_cfg = frax_config_for_preset(toy.preset).with_overrides(floor_margin=0.01)
    support_cfg = _with_contact_mode(base_cfg, "support")
    motion = _flat_object_motion(synthetic_terrain_motion, frames=12)
    pipe = _pipeline(
        toy,
        motion,
        calibration,
        frax=support_cfg,
        foot_anti_slip_mode="no_slip",
        object_contact_targets=True,
        post_smoother=True,
        smoother_cbf_project=True,
    )

    res = pipe.run(motion)
    assert np.isfinite(res.joint_q).all()
    assert len(fake_support) == 1
    rec = fake_support[0]
    assert rec["terrain"] is False
    assert rec["floor_z"] == pytest.approx(0.01)
    assert rec["side_indices"] == (0, 1)

    frax_meta = res.meta["frax"]
    assert res.meta["objects_grounded"] is True
    assert "objects" in frax_meta["constraints"]
    assert "floor" in frax_meta["constraints"]
    assert "support_contact" in frax_meta["constraints"]
    assert frax_meta["objects"] == 1
    assert frax_meta["object_hand_points"] > 0
    assert "object_contact" in frax_meta
    sc_meta = frax_meta["support_contact"]
    assert sc_meta["surface"] == "flat"
    assert sc_meta["floor_z_margin_m"] == pytest.approx(0.01)
    assert sc_meta["has_sole_target_normal"] is False
    assert sc_meta["stance_frames_per_foot"] == [12, 12]


# --- off path unchanged ---------------------------------------------------------------------


def test_off_path_unchanged_without_support_module(
    toy, calibration, synthetic_terrain_motion, monkeypatch
) -> None:
    monkeypatch.setitem(sys.modules, "hhtools.retarget.frax_backend.support", None)
    base_cfg = _with_contact_mode(frax_config_for_preset(toy.preset), "off")
    motion = _one_leg_stance_motion(synthetic_terrain_motion, frames=10, terrain=True)
    pipe = _pipeline(
        toy,
        motion,
        calibration,
        frax=base_cfg,
        foot_anti_slip_mode="no_slip",
    )
    res = pipe.run(motion)
    assert np.isfinite(res.joint_q).all()
    assert res.meta["frax"]["contact_mode"] == "off"
    assert "support_contact" not in res.meta["frax"]["constraints"]
    assert "support_contact" not in res.meta["frax"]


# --- real support integration -------------------------------------------


def test_real_support_constraint_integration(toy, calibration, synthetic_terrain_motion) -> None:
    base_cfg = frax_config_for_preset(toy.preset)
    support_cfg = _with_contact_mode(base_cfg, "support")

    m_terr = _one_leg_stance_motion(synthetic_terrain_motion, frames=12, terrain=True)
    res_t = _pipeline(
        toy,
        m_terr,
        calibration,
        frax=support_cfg,
        foot_anti_slip_mode="no_slip",
        terrain_margin=0.01,
        post_smoother=True,
    ).run(m_terr)
    assert np.isfinite(res_t.joint_q).all()
    assert "support_contact" in res_t.meta["frax"]["constraints"]
    contact = res_t.meta["frax"]["support_contact"]
    assert contact["surface"] == "terrain"
    assert contact["stance_frames_per_foot"] == [12, 0]
    assert contact["final_stance_p95_clearance_m"] < 0.005

    m_obj = _flat_object_motion(synthetic_terrain_motion, frames=12)
    res_o = _pipeline(
        toy,
        m_obj,
        calibration,
        frax=support_cfg,
        foot_anti_slip_mode="no_slip",
        object_contact_targets=True,
        post_smoother=True,
    ).run(m_obj)
    assert np.isfinite(res_o.joint_q).all()
    assert "support_contact" in res_o.meta["frax"]["constraints"]
    assert "objects" in res_o.meta["frax"]["constraints"]
    assert res_o.meta["frax"]["support_contact"]["surface"] == "flat"


def test_scene_without_stance_has_no_clearance_percentile(
    toy, calibration, synthetic_terrain_motion, monkeypatch
) -> None:
    motion = _one_leg_stance_motion(synthetic_terrain_motion, frames=12)
    monkeypatch.setattr(sp, "_terrain_stance_mask", lambda *a, **kw: np.zeros((12, 2), dtype=bool))
    pipe = _pipeline(
        toy,
        motion,
        calibration,
        frax=FraxConfig.from_profile("emr", contact_mode="support"),
        foot_anti_slip_mode="no_slip",
    )
    stats = pipe.run(motion).meta["frax"]["support_contact"]
    assert stats["any_stance_frames"] == 0
    assert stats["final_stance_p95_clearance_m"] is None


def test_slope_guard_measures_normal_gap_and_tangent_motion():
    from types import SimpleNamespace

    grid = SimpleNamespace(column_height_at=lambda xy: 0.75 * xy[..., 0])
    normal = np.array([-0.6, 0.0, 0.8])
    pts = np.zeros((3, 1, 3))
    pts[:, 0, 2] = [0.0024, 0.0026, 0.0024]
    normals = np.tile(normal, (3, 1, 1))
    normals[2] = np.nan
    gaps = _support_contact_guard_gaps(
        pts, ((0, 1),), np.ones((3, 1), dtype=bool), 30.0,
        grid=grid, surface_margin=0.0, band_m=0.002, sole_target_normal=normals,
    )
    np.testing.assert_allclose(gaps[:, 0], pts[:, 0, 2])
    np.testing.assert_allclose(gaps[:, 1], [0.00008, -0.00008, -0.0004])
    assert gaps[1, 2] == pytest.approx(sp._SUPPORT_SLIP_TOL_MPS / 30 - 0.00012)
