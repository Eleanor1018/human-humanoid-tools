"""Worker tasks for one operator-registered motion. Reuse the installed CLI."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .models import Kind, Name
from .tasks import Invocation, TaskContext


class _Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    robot: Name
    skeleton: Name | None = None


class _Retarget(_Target):
    backend: Kind = "frax"
    alternatives: dict[Kind, _Target] = Field(default_factory=dict)

    def target(self, backend: str) -> _Target:
        if backend == self.backend:
            return self
        if backend not in self.alternatives:
            raise ValueError("solver is not configured on this worker")
        return self.alternatives[backend]


class _Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    backend: Kind | None = None
    limit_frames: int | None = Field(default=None, ge=1)


def configured_backends(settings: dict[str, Any]) -> list[str]:
    config = _Retarget.model_validate(settings)
    return [config.backend, *config.alternatives]


def _export_motion(folder: Path) -> None:
    """Keep CLI provenance private. Share only the portable trajectory and format fields."""
    import numpy as np

    fields = (
        "hhtools_export",
        "format",
        "retarget_backend",
        "robot_name",
        "joint_q",
        "root_quat_format",
        "root_coord_count",
        "dof_names",
        "sample_rate",
        "smpl_scale",
        "z_offset",
        "flight_preserved",
        "sole_grounded",
        "terrain_grounded",
        "objects_grounded",
    )
    with np.load(folder / "original.npz", allow_pickle=False) as data:
        arrays = {field: data[field] for field in fields if field in data}
    q = arrays["joint_q"]
    if (
        q.ndim != 2
        or not len(q)
        or q.shape[1] != len(arrays["dof_names"]) + 7
        or not np.isfinite(q).all()
    ):
        raise ValueError("invalid joint trajectory")
    with (folder / "motion.npz").open("xb") as stream:
        np.savez_compressed(stream, **arrays)


def retarget(context: TaskContext) -> Invocation:
    config = _Retarget.model_validate(context.settings)
    options = _Options.model_validate(context.options)
    if not context.asset.is_file():
        raise ValueError("retarget expects one motion")
    args = [sys.executable, "-m", "hhtools.cli"]
    backend = options.backend or config.backend
    target = config.target(backend)
    if backend in ("newton", "frax"):
        args.extend(["retarget", "run"])
        if options.limit_frames is not None:
            args.extend(["--limit-frames", str(options.limit_frames)])
        if target.skeleton:
            args.extend(["--calibration-reference", target.skeleton])
    else:
        from hhtools.plugins import require_remote_backend

        require_remote_backend(backend)
        if options.limit_frames is not None:
            raise ValueError("plugin expects a complete motion")
        args.extend(["plugins", "run"])
        if target.skeleton:
            args.extend(["--skeleton", target.skeleton])
    args.extend([str(context.asset), "--robot", target.robot, "--backend", backend])
    args.extend(["--output", str(context.output / "original.npz")])
    return Invocation(tuple(args), ("motion.npz",), finalize=_export_motion)


def inspect(context: TaskContext) -> Invocation:
    if context.options or context.settings or not context.asset.is_file():
        raise ValueError("inspect takes one registered file and no options")
    return Invocation(
        (sys.executable, "-m", __name__, str(context.asset), str(context.output)),
        ("summary.json",),
    )


def summarize(source: Path, destination: Path) -> None:
    from hhtools.io import load_motion

    motion = load_motion(source)
    summary = {
        "frames": motion.num_frames,
        "bones": motion.num_bones,
        "fps": motion.framerate,
        "duration_seconds": motion.duration,
    }
    (destination / "summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    summarize(Path(sys.argv[1]), Path(sys.argv[2]))
