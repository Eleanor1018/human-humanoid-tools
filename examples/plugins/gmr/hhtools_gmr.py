"""First-party adapter to YanjieZe/GMR. Upstream code and robot assets stay external."""

from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path

import numpy as np

from hhtools.plugins import BodyStep, PluginError, SolverPlugin, StreamContext

# HHTools exposes normalized Z-up, metre, xyzw world poses. The LAFAN1
# convention in GMR/utils/lafan1.py combines ankle positions and toe rotations.
_SLOTS = {
    "Hips": "pelvis",
    "Spine2": "chest",
    **{
        side + joint: f"{side.lower()}_{slot}"
        for side in ("Left", "Right")
        for joint, slot in (
            ("UpLeg", "hip"),
            ("Leg", "knee"),
            ("Arm", "shoulder"),
            ("ForeArm", "elbow"),
            ("Hand", "wrist"),
            ("FootMod", "ankle"),
        )
    },
}
_REQUIRED = frozenset(_SLOTS.values()) | {"left_foot", "right_foot"}


def _probe():
    spec = find_spec("general_motion_retargeting")
    if not spec or not spec.origin:
        return "install the official GMR source checkout in editable mode"
    package = Path(spec.origin).resolve().parent
    if not (package.parent / "assets/unitree_g1/g1_mocap_29dof.xml").is_file():
        return "GMR G1 assets missing, use the editable checkout"
    if not (package / "ik_configs/bvh_lafan1_to_g1.json").is_file():
        return "GMR LAFAN1 mapping missing"
    return None


def _validate_motion(motion):
    bones = set(motion.hierarchy.bone_names)
    expected = (set(_SLOTS) - {"LeftFootMod", "RightFootMod"}) | {
        "LeftFoot",
        "RightFoot",
        "LeftToe",
        "RightToe",
    }
    if not expected.issubset(bones):
        raise PluginError("missing LAFAN1 bones: " + ", ".join(sorted(expected - bones)))
    if motion.terrain is not None or motion.objects or motion.up_axis != "Z":
        raise PluginError("GMR expects Z-up LAFAN1 motion without terrain or objects")


def _offline(motion, robot, *, skeleton, options):
    from hhtools.retarget.teleop import TeleopConfig, TeleopEngine

    if options:
        raise PluginError("GMR clip replay takes no backend options")
    config = TeleopConfig(
        backend="gmr",
        skeleton=skeleton,
        mode="full",
        hands_mode="off",
        nominal_fps=motion.framerate,
    )
    with TeleopEngine(robot, config) as engine:
        retargeted, _ = engine.replay_motion(motion)
    return retargeted


def _frame(poses):
    missing = sorted(
        slot for slot in _REQUIRED if slot not in poses or poses[slot].weight_scale <= 0
    )
    if missing:
        raise PluginError("GMR needs LAFAN1 trackers: " + ", ".join(missing))
    result = {}
    for bone, slot in _SLOTS.items():
        rotation = slot.replace("_ankle", "_foot")
        result[bone] = [poses[slot].pos.copy(), poses[rotation].quat_xyzw[[3, 0, 1, 2]]]
    return result


def _indices(model, dofs):
    if len(dofs) != 29 or model.nq != 36 or model.njnt != 30:
        raise PluginError("GMR needs the G1 floating base and 29 hinge joints")
    # Use actual MuJoCo qpos addresses, not motor order or velocity indices.
    addresses = {model.joint(i).name: int(model.jnt_qposadr[i]) for i in range(1, 30)}
    if set(addresses) != set(dofs) or set(addresses.values()) != set(range(7, 36)):
        raise PluginError("GMR and target G1 joint names/addresses disagree")
    return np.array([0, 1, 2, 4, 5, 6, 3, *(addresses[name] for name in dofs)])


class GMRSession:
    def __init__(self, ctx: StreamContext):
        from general_motion_retargeting import GeneralMotionRetargeting

        self.height = ctx.config.human_height_m or 1.75
        self.gmr = GeneralMotionRetargeting(
            src_human="bvh_lafan1",
            tgt_robot="unitree_g1",
            actual_human_height=self.height,
            solver="daqp",
            verbose=False,
        )
        self.order = _indices(self.gmr.model, ctx.robot.dof_names())
        self.initial = self.gmr.configuration.data.qpos.copy()

    def reset(self):
        self.gmr.configuration.update(self.initial.copy())

    def warmup(self, modes, warmup_steps):
        # GMR constructs its model eagerly. Do not seed IK with a synthetic pose.
        self.reset()

    def _check_height(self, height):
        if height is not None and not np.isclose(self.height, height):
            raise PluginError("GMR uses fixed stature, configure human_height_m before streaming")

    def calibrate(self, poses, *, human_height_m=None):
        self._check_height(human_height_m)
        _frame(poses)
        self.reset()
        return {"human_height_m": self.height, "mapping": "bvh_lafan1"}

    def step(self, poses, dt, *, mode, human_height_m):
        self._check_height(human_height_m)
        frame = _frame(poses)
        previous = self.gmr.configuration.data.qpos.copy()
        try:
            q = np.asarray(self.gmr.retarget(frame), dtype=np.float64)[self.order]
            if not np.isfinite(q).all() or not np.isclose(np.linalg.norm(q[3:7]), 1, atol=1e-4):
                raise PluginError("GMR returned an invalid pose")
        except Exception:
            self.gmr.configuration.update(previous)
            raise
        return BodyStep(q)

    def close(self):
        self.gmr = None


plugin = SolverPlugin(
    id="gmr",
    label="GMR · LAFAN1 → Unitree G1",
    version="0.1.0",
    api_version=1,
    modes=("full",),
    robots=("g1_29dof", "unitree_g1"),
    urdf_stems=("g1_29dof",),
    skeletons=("lafan1",),
    dependencies=(
        "general_motion_retargeting",
        "mujoco",
        "daqp",
        "mink",
        "torch",
        "imageio",
        "loop_rate_limiters",
        "qpsolvers",
    ),
    stream_factory=GMRSession,
    offline=_offline,
    validate_motion=_validate_motion,
    probe=_probe,
)
