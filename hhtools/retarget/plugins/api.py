"""Version 1 of the optional HHTools solver interface. No native solver imports."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from numpy.typing import ArrayLike

    from hhtools.core.motion import Motion
    from hhtools.retarget.retarget_result import RetargetedMotion
    from hhtools.retarget.teleop.filters import ConditionedTrackerState
    from hhtools.retarget.teleop.locomotion import TeleopLocomotionConfig
    from hhtools.robot.loader import URDFRobotModel

API_VERSION = 1
ENTRY_POINT_GROUP = "hhtools.solvers"


class PluginError(ValueError):
    """A named solver could not be selected or violated the plugin contract."""


@dataclass(frozen=True)
class StreamContext:
    """Immutable session parameters. Every call to the factory owns fresh solver state."""

    robot: URDFRobotModel
    config: TeleopLocomotionConfig
    skeleton: str
    locked_hand_joints: tuple[str, ...]
    hands_mode: str = "auto"


@dataclass(frozen=True)
class BodyStep:
    """One robot pose in robot.dof_names() order. QP telemetry is optional."""

    joint_q: ArrayLike
    qp_converged: bool | None = None
    qp_iters: int | None = None
    max_slack: float | None = None
    nonfinite_fallback: bool = False
    qp_slack_rejected: bool = False
    qp_ruiz_fallback: bool = False
    reach_clamped_sides: tuple[str, ...] = ()


class StreamingSolver(Protocol):
    """Causal, one-session solver. Do not mutate or retain tracker inputs."""

    def step(
        self,
        poses: Mapping[str, ConditionedTrackerState],
        dt: float,
        *,
        mode: str,
        human_height_m: float | None,
    ) -> BodyStep: ...

    def reset(self) -> None: ...

    def warmup(self, modes: Sequence[str], warmup_steps: int) -> None: ...

    def calibrate(
        self,
        poses: Mapping[str, ConditionedTrackerState],
        *,
        human_height_m: float | None,
    ) -> dict[str, Any]: ...

    def close(self) -> None: ...


class OfflineSolver(Protocol):
    """An optional whole-motion entry point. The host validates the returned trajectory."""

    def __call__(
        self,
        motion: Motion,
        robot: URDFRobotModel,
        *,
        skeleton: str,
        options: Mapping[str, Any],
    ) -> RetargetedMotion: ...


@dataclass(frozen=True)
class SolverPlugin:
    """Lightweight descriptor exported by a trusted installed entry point."""

    id: str
    label: str
    version: str
    api_version: int
    stream_factory: Callable[[StreamContext], StreamingSolver] | None = None
    offline: OfflineSolver | None = None
    modes: tuple[str, ...] = ()
    robots: tuple[str, ...] = ()
    skeletons: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    supports_hands: bool = False
    validate_motion: Callable[[Motion], None] | None = None
    # A lightweight install check, e.g. for model assets not included in a wheel.
    probe: Callable[[], str | None] | None = None
    # HHTools may derive a preset ID from the containing directory. Opt in to
    # accepting specific URDF filenames too, then verify the actual model at creation.
    urdf_stems: tuple[str, ...] = ()
    # Offline solvers opt in independently. Scene data stays on Motion.
    supports_objects: bool = False
    supports_terrain: bool = False
