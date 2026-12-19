"""Validate plugin boundaries without changing the built-in IK implementations."""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from .api import BodyStep, PluginError, StreamContext
from .registry import _frax, check_target, get_plugin, require_remote_backend


def _invoke(plugin, fn, *args, **kwargs):
    """Isolate ordinary plugin errors, including dependencies that call sys.exit()."""
    try:
        return fn(*args, **kwargs)
    except PluginError:
        raise
    except (Exception, SystemExit) as exc:
        raise PluginError(f"{plugin.id} solver failed ({type(exc).__name__})") from exc


def _check_poses(value, shape):
    q = np.asarray(value, dtype=np.float32)
    if q.shape != shape or not np.isfinite(q).all():
        raise PluginError(f"solver returned invalid or nonfinite joint_q, expected {shape}")
    if not np.allclose(np.linalg.norm(q[..., 3:7], axis=-1), 1, atol=1e-3):
        raise PluginError("solver returned invalid root quaternion")
    return q


def run_offline(backend, motion, robot, *, skeleton="", options=None, remote=False):
    """Run an explicitly selected whole-clip plugin on an already loaded Motion."""

    from hhtools.retarget.retarget_result import RetargetedMotion

    plugin = get_plugin(backend, remote=remote)
    if plugin.offline is None:
        raise PluginError(f"{backend} does not implement offline solving")
    check_target(
        plugin, robot.preset.name, skeleton, urdf_path=getattr(robot.preset, "urdf_path", None)
    )
    if getattr(motion, "objects", None) and not plugin.supports_objects:
        raise PluginError(f"{backend} cannot handle a motion with scene objects")
    if getattr(motion, "terrain", None) is not None and not plugin.supports_terrain:
        raise PluginError(f"{backend} cannot handle a motion with terrain")
    if plugin.validate_motion is not None:
        _invoke(plugin, plugin.validate_motion, motion)
    dofs = tuple(robot.dof_names())
    frames = motion.num_frames
    rate = motion.framerate
    if len(set(dofs)) != len(dofs) or frames <= 0 or not (math.isfinite(rate) and rate > 0):
        raise PluginError("invalid offline source rate, frame count, or target DOFs")
    result = _invoke(
        plugin, plugin.offline, motion, robot, skeleton=skeleton, options=dict(options or {})
    )
    if (
        not isinstance(result, RetargetedMotion)
        or result.root_coord_count != 7
        or tuple(result.dof_names) != dofs
        or not math.isclose(result.sample_rate, rate, rel_tol=1e-6)
    ):
        raise PluginError(f"{backend} returned incompatible motion metadata")
    return replace(
        result,
        joint_q=_check_poses(result.joint_q, (frames, 7 + len(dofs))),
        meta={**result.meta, "retarget_backend": backend, "plugin_version": plugin.version},
    )


class _PluginBody:
    """Adapt a session to the existing body/hand pipeline. Each engine owns this object."""

    floor_active = False
    self_collision_active = False
    compile_count = 0
    warmed_modes: tuple[str, ...] = ()

    def __init__(self, plugin, context):
        self.plugin = plugin
        self.context = context
        self.mode = context.config.mode
        self.dof_names = tuple(context.robot.dof_names())
        if len(set(self.dof_names)) != len(self.dof_names):
            raise PluginError("duplicate robot DOF names")
        self.solver = _invoke(plugin, plugin.stream_factory, context)
        if not all(
            callable(getattr(self.solver, name, None))
            for name in ("warmup", "reset", "calibrate", "step", "close")
        ):
            raise PluginError(f"invalid stream session from {plugin.id}")
        self.degraded_reasons = tuple(
            f"{feature}_constraint_unavailable"
            for feature in ("floor", "self_collision")
            if getattr(context.config, f"enable_{feature}")
        )

    def validate_motion(self, motion):
        if getattr(motion, "objects", None) or getattr(motion, "terrain", None) is not None:
            raise PluginError("a pose stream cannot convey scene geometry, use an offline solver")
        if self.plugin.validate_motion is not None:
            _invoke(self.plugin, self.plugin.validate_motion, motion)

    def warmup(self, modes=None, *, freeze_gc=False, warmup_steps=3):
        selected = modes or self.mode
        if selected == "all":
            selected = self.plugin.modes
        if isinstance(selected, str):
            selected = (selected,)
        if not set(selected).issubset(self.plugin.modes):
            raise PluginError(f"{self.plugin.id} supports only {self.plugin.modes}")
        _invoke(self.plugin, self.solver.warmup, tuple(selected), warmup_steps)
        self.warmed_modes = tuple(dict.fromkeys((*self.warmed_modes, *selected)))
        return {"modes": list(self.warmed_modes), "gc_frozen": False}

    def step(self, poses, dt, *, mode, human_height_m, allow_lazy_compile):
        if mode not in self.plugin.modes or (
            not allow_lazy_compile and mode not in self.warmed_modes
        ):
            raise PluginError(f"unsupported or unwarmed mode {mode!r} for {self.plugin.id}")
        if not math.isfinite(dt) or dt <= 0:
            raise PluginError("stream time step must be positive and finite")
        start = time.perf_counter()
        result = _invoke(
            self.plugin, self.solver.step, poses, dt, mode=mode, human_height_m=human_height_m
        )
        if not isinstance(result, BodyStep):
            raise PluginError("stream plugin must return BodyStep")
        # Callers retain poses for clip export. Solvers may reuse one native scratch buffer.
        q = _check_poses(result.joint_q, (7 + len(self.dof_names),)).copy()
        if (
            (result.max_slack is not None and not math.isfinite(result.max_slack))
            or (result.qp_iters is not None and type(result.qp_iters) is not int)
            or (result.qp_converged is not None and type(result.qp_converged) is not bool)
            or not all(
                type(flag) is bool
                for flag in (
                    result.qp_ruiz_fallback,
                    result.qp_slack_rejected,
                    result.nonfinite_fallback,
                )
            )
            or not all(isinstance(s, str) for s in result.reach_clamped_sides)
        ):
            raise PluginError("invalid solver diagnostics")
        self.mode = mode
        return _TimedStep(
            **vars(replace(result, joint_q=q)),
            dt=dt,
            mode=mode,
            solve_ms=(time.perf_counter() - start) * 1000,
        )

    def calibrate(self, poses, *, human_height_m=None):
        values = _invoke(self.plugin, self.solver.calibrate, poses, human_height_m=human_height_m)
        if not isinstance(values, dict) or {"type", "seq"}.intersection(values):
            raise PluginError("invalid calibration metadata")
        try:
            json.dumps(values, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise PluginError("calibration metadata must be JSON-serializable") from exc
        return values

    def reset(self):
        self.mode = self.context.config.mode
        _invoke(self.plugin, self.solver.reset)

    def close(self):
        try:
            _invoke(self.plugin, self.solver.close)
        except PluginError:
            logging.getLogger(__name__).exception("failed to close solver %s", self.plugin.id)


@dataclass(frozen=True, kw_only=True)
class _TimedStep(BodyStep):
    dt: float
    mode: str
    solve_ms: float


def create_stream(backend: str, context: StreamContext, *, remote: bool = False) -> Any:
    """Build the built-in FRAX body or adapt one external streaming session."""

    if remote:
        require_remote_backend(backend)
    if backend == "frax":
        # Keep optional imports, compile order, and native XLA cache semantics unchanged.
        return _frax(context)
    plugin = get_plugin(backend)
    if plugin.stream_factory is None:
        raise PluginError(f"{backend} does not implement streaming")
    check_target(
        plugin,
        context.robot.preset.name,
        context.skeleton,
        urdf_path=getattr(context.robot.preset, "urdf_path", None),
    )
    if context.config.mode not in plugin.modes:
        raise PluginError(f"{backend} supports only {plugin.modes}")
    if (context.locked_hand_joints or context.hands_mode == "on") and not plugin.supports_hands:
        raise PluginError(f"{backend} does not support hands, select hands=off")
    return _PluginBody(plugin, context)
