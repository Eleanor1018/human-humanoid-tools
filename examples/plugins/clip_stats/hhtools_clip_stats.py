"""A CPU task for floating-base humanoid clips with revolute joints."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from zipfile import ZipFile

if TYPE_CHECKING:
    from hhtools.remote.tasks import Invocation, TaskContext

_OUTPUT = "stats.json"
_MAX_ELEMENTS = 8 * 1024 * 1024


def factory(context: TaskContext) -> Invocation:
    """Validate operator configuration and prepare an isolated, fixed Python program."""
    from hhtools.remote.tasks import Invocation

    if context.options or context.settings:
        raise ValueError("clip_stats accepts no options or settings")
    if not context.resource.startswith("cpu:"):
        raise ValueError("clip_stats requires a CPU slot")
    source = context.asset
    if not source.is_absolute() or source.suffix.lower() != ".npz" or not source.is_file():
        raise ValueError("register an absolute robot NPZ asset")
    if not context.output.is_absolute() or not context.output.is_dir():
        raise ValueError("expected a job directory")
    return Invocation(
        (sys.executable, "-I", str(Path(__file__).resolve()), str(source), str(context.output)),
        (_OUTPUT,),
    )


def _array(archive: ZipFile, key: str):
    """Read bounded NPY members. Never extract archive paths or deserialize Python objects."""
    import numpy as np

    info = archive.getinfo(key + ".npy")
    motion = key in {"joint_q", "qpos", "q"}
    limit = _MAX_ELEMENTS * 8 if motion else 256 * 1024
    if info.file_size > limit + 16384:
        raise ValueError("array too large")
    with archive.open(info) as stream:
        version = np.lib.format.read_magic(stream)
        read_header = {
            (1, 0): np.lib.format.read_array_header_1_0,
            (2, 0): np.lib.format.read_array_header_2_0,
        }.get(version)
        if read_header is None:
            raise ValueError("unsupported NPY format")
        shape, fortran, dtype = read_header(stream)
        count = math.prod(shape)
        size = count * dtype.itemsize
        if (
            dtype.kind not in ("iuf" if motion else "iufUS")
            or count > _MAX_ELEMENTS
            or any(n <= 0 for n in shape)
            or size > limit
            or size != info.file_size - stream.tell()
        ):
            raise ValueError("invalid array type, shape or size")
        return np.frombuffer(stream.read(), dtype=dtype).reshape(
            shape, order="F" if fortran else "C"
        )


def _text(value):
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def summarize(source: Path) -> dict:
    import numpy as np

    with ZipFile(source) as archive:
        members = archive.namelist()
        if len(set(members)) != len(members):
            raise ValueError("duplicate NPZ member")
        keys = {name[:-4] for name in members if name.endswith(".npy")}

        def scalar(key):
            a = _array(archive, key)
            if a.shape not in ((), (1,)):
                raise ValueError(f"expected scalar {key}")
            return _text(a.item())

        key = next((k for k in ("joint_q", "qpos", "q") if k in keys), None)
        if key is None:
            raise ValueError("missing robot trajectory")
        q = _array(archive, key).astype(np.float64, copy=False)
        if q.ndim != 2 or not 8 <= q.shape[1] <= 263 or not np.isfinite(q).all():
            raise ValueError("expected finite (frames, 7 + DOFs) robot trajectory")
        frames, dofs = q.shape[0], q.shape[1] - 7
        if "root_coord_count" in keys and int(scalar("root_coord_count")) != 7:
            raise ValueError("expected a floating root")
        if "root_quat_format" in keys and scalar("root_quat_format").lower() not in (
            "xyzw",
            "wxyz",
        ):
            raise ValueError("unknown quaternion format")
        rate_key = next((k for k in ("sample_rate", "fps", "framerate") if k in keys), None)
        rate = float(scalar(rate_key)) if rate_key else None
        if rate is not None and not (math.isfinite(rate) and rate > 0):
            raise ValueError("invalid sample rate")
        names = None
        if "dof_names" in keys:
            labels = _array(archive, "dof_names")
            if labels.shape != (dofs,) or labels.dtype.kind not in "SU":
                raise ValueError("invalid DOF names")
            names = [_text(x).strip() for x in labels.tolist()]
            if not all(names) or len(set(names)) != dofs:
                raise ValueError("empty or duplicate DOF names")

    xyz = q[:, :3]
    quat = q[:, 3:7]
    lengths = np.linalg.norm(quat, axis=1)
    if not np.allclose(lengths, 1, atol=1e-3):
        raise ValueError("expected unit root quaternions")
    quat = quat / lengths[:, None]
    # The absolute inner product is invariant to sign and to xyzw vs wxyz storage.
    dot = np.einsum("ij,ij->i", quat[1:], quat[:-1])
    turns = 2.0 * np.arccos(np.clip(np.abs(dot), 0.0, 1.0))
    return {
        "schema": "hhtools.clip_stats.v1",
        "units": {"length": "m", "angle": "rad", "time": "s", "sample_rate": "Hz"},
        "source_array": key,
        "frames": frames,
        "dofs": dofs,
        "dof_names": names,
        "sample_rate_hz": rate,
        "duration_s": (frames - 1) / rate if rate else None,
        "root_path_m": float(np.linalg.norm(np.diff(xyz, axis=0), axis=1).sum()),
        "root_displacement_m": float(np.linalg.norm(xyz[-1] - xyz[0])),
        "root_range_xyz_m": np.ptp(xyz, axis=0).tolist(),
        "root_rotation_path_rad": float(turns.sum()),
        "joint_range_rad": np.ptp(q[:, 7:], axis=0).tolist(),
    }


if __name__ == "__main__":
    payload = json.dumps(summarize(Path(sys.argv[1])), allow_nan=False, indent=2)
    with (Path(sys.argv[2]) / _OUTPUT).open("x", encoding="utf-8") as out:
        out.write(payload + "\n")


factory.manifest = {
    "title": "Robot motion statistics",
    "version": "1.0.0",
    "resource": "cpu",
    "input_format": "robot.v1",
    "outputs": {"stats.json": "summary"},
    "options": {"type": "object", "additionalProperties": False},
}
