"""Headless UMR surface retargeting with precomputed correspondence slots."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from hhtools.remote.tasks import Invocation, TaskContext


def _file(value: str | Path) -> Path:
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise ValueError("expected a trusted absolute file")
    return path


def _export(folder: Path, xml: Path) -> None:
    import mujoco as mj

    # UMR writes robot_joint_names as an object array. Read the exact configured
    # model instead of unpickling object columns or trusting a path in the NPZ.
    model = mj.MjModel.from_xml_path(str(xml))
    if not model.njnt or model.jnt_type[0] != mj.mjtJoint.mjJNT_FREE:
        raise ValueError("expected one leading free root")
    names = []
    for i in range(1, model.njnt):
        joint = model.joint(i)
        if joint.type[0] not in (mj.mjtJoint.mjJNT_HINGE, mj.mjtJoint.mjJNT_SLIDE):
            raise ValueError("expected scalar joints")
        names.append(joint.name)
    if not names or not all(names) or len(set(names)) != len(names):
        raise ValueError("missing or ambiguous joint names")
    with np.load(folder / "umr.npz", allow_pickle=False) as data:
        if Path(data["robot_xml"].item()).resolve() != xml.resolve():
            raise ValueError("unexpected UMR robot")
        q, fps, ids = data["qpos"], float(data["fps"].item()), data["frame_ids"]
    if (
        q.ndim != 2
        or q.shape[1] != model.nq
        or not len(q)
        or q.dtype.kind != "f"
        or not np.isfinite(q).all()
        or not 0 < fps <= 1000
        or ids.shape != (len(q),)
        or ids.dtype.kind not in "iu"
        or not np.all(np.diff(ids.astype(np.int64)) == 1)
        or not np.allclose(np.linalg.norm(q[:, 3:7], axis=1), 1, atol=0.001)
    ):
        raise ValueError("invalid or discontinuous UMR trajectory")
    out = q.copy()
    out[:, 3:7] = q[:, [4, 5, 6, 3]]
    with (folder / "motion.npz").open("xb") as stream:
        np.savez_compressed(
            stream,
            joint_q=out,
            dof_names=np.asarray(names),
            sample_rate=fps,
            root_quat_format="xyzw",
            root_coord_count=7,
            retarget_backend="umr",
        )


def retarget(ctx: TaskContext) -> Invocation:
    config = ctx.settings
    root = Path(config["repo"])
    script = _file(root / "scripts/retarget_smpl_to_humanoid_surface_vector.py")
    python = _file(config["python"])
    xml = _file(config["mjcf"])
    slot = _file(config["slots"])
    index = ctx.options.get("sequence", 0)
    if (
        not ctx.resource.startswith("cpu:")
        or not os.access(python, os.X_OK)
        or ctx.options.keys() - {"sequence"}
        or type(index) is not int
        or not 0 <= index < 2**31
    ):
        raise ValueError("invalid UMR task")
    return Invocation(
        (
            str(python),
            "-u",
            str(script),
            "--config",
            str(_file(config["config"])),
            "--robot-xml",
            str(xml),
            "--slots",
            str(slot),
            "--data",
            str(_file(ctx.asset)),
            "--force-no-floating-root",
            "--smplx-device",
            "cpu",
            "--seq-index",
            str(index),
            "--start",
            "0",
            "--end",
            "-1",
            "--stride",
            "1",
            "--max-frames",
            "0",
            "--out",
            str(ctx.output / "umr.npz"),
        ),
        ("motion.npz",),
        cwd=root,
        environment={"PYTHONNOUSERSITE": "1"},
        finalize=lambda folder: _export(folder, xml),
    )


retarget.manifest = {
    "title": "UMR · SMPL-X",
    "version": "1.0.0",
    "resource": "cpu",
    "input_format": "umr.smplx",
    "outputs": {"motion.npz": "robot.v1"},
    "options": {
        "type": "object",
        "properties": {"sequence": {"type": "integer", "minimum": 0, "maximum": 2147483647}},
        "additionalProperties": False,
    },
}
