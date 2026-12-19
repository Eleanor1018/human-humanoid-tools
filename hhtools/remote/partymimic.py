"""RP1 conversion and fixed PartyMimic b883605 invocations for trusted workers."""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .models import Name
from .tasks import Invocation, TaskContext

# b883605 MotionLib resamples before simulation, regardless of the source rate.
_CONTROL_DT = 0.02


class _Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    seed: int = Field(default=0, ge=0, le=2**31 - 1)


class _Train(_Options):
    iterations: int = Field(default=1500, ge=1, le=2**31 - 1)
    num_envs: int = Field(default=2048, ge=1, le=2**20)
    resume: Name | None = None
    init: Name | None = None


class _Evaluate(_Options):
    checkpoint: Name
    record: bool = False


def _file(value: str | Path, suffix: str = "") -> Path:
    path = Path(value)
    if not path.is_absolute() or not path.is_file() or (suffix and path.suffix != suffix):
        raise ValueError("expected an absolute path to an operator-managed file")
    return path


def _inputs(asset: Path) -> list[Path]:
    if not asset.is_absolute() or asset.is_symlink() or glob.has_magic(str(asset)):
        raise ValueError("expected an absolute, literal asset location")
    if asset.is_dir():
        files = sorted(p for p in asset.glob("*.npz") if not p.name.startswith("."))
    else:
        files = [asset]
    if not files or any(f.is_symlink() or not f.is_file() or f.suffix != ".npz" for f in files):
        raise ValueError("expected regular NPZ clips in one flat directory")
    return files


def _joint_order(mjcf: Path) -> list[str]:
    # The pinned RP1 model is a flat XML document. Refuse constructs that need
    # MuJoCo expansion before the order of non-free scalar joints can be known.
    root = ET.parse(_file(mjcf, ".xml")).getroot()
    if any(root.find(".//" + tag) is not None for tag in ("include", "replicate", "attach")):
        raise ValueError("use the expanded RP1 MJCF")
    joints = [j for j in root.findall("./worldbody//joint") if j.get("type", "hinge") != "free"]
    names = [j.get("name", "") for j in joints]
    if (
        len(names) != 28
        or len(set(names)) != 28
        or not all(names)
        or any(j.get("type", "hinge") != "hinge" for j in joints)
    ):
        raise ValueError("expected 28 unique RP1 hinge joints in MJCF order")
    return names


def _text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if not isinstance(value, str):
        raise ValueError("invalid string metadata")
    return value


def _fps(data: Any, n: int) -> float:
    rates = [data[key].item() for key in ("fps", "sample_rate") if key in data]
    if not rates or not all(
        type(hz) in {float, int} and 0 < hz <= 10000 and math.isclose(hz, rates[0], rel_tol=1e-6)
        for hz in rates
    ):
        raise ValueError("missing or inconsistent sample rate")
    fps = float(rates[0])
    if n < 2 or (n - 1) / fps < _CONTROL_DT:
        raise ValueError("each clip needs at least two samples on the 50 Hz timeline")
    return fps


def _numeric(value: np.ndarray) -> np.ndarray:
    if value.dtype.kind not in "fiu":
        raise ValueError("expected numerical motion data")
    with np.errstate(over="ignore"):
        result = value.astype(np.float32, copy=False)
    if not np.isfinite(result).all():
        raise ValueError("non-finite motion data")
    return result


def _unit(quat: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(quat.astype(np.float64), axis=1, keepdims=True)
    if np.any(np.abs(norm - 1) > 1e-3):
        raise ValueError("invalid root quaternion norm")
    return (quat / norm).astype(np.float32)


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _convert(source: Path, target: Path, order: list[str]) -> dict[str, Any]:
    with np.load(source, allow_pickle=False) as data:
        if _text(data["root_quat_format"].item()) != "xyzw":
            raise ValueError("expected explicit xyzw root quaternion metadata")
        if "root_coord_count" in data and data["root_coord_count"].item() != 7:
            raise ValueError("expected seven root coordinates")
        labels = data["dof_names"]
        if labels.ndim != 1:
            raise ValueError("expected a vector of joint names")
        names = [_text(x) for x in labels.tolist()]
        if not all(names) or len(set(names)) != len(names) or not set(order).issubset(names):
            raise ValueError("joint names must uniquely cover the RP1 model")
        q = _numeric(data["joint_q"])
        if q.ndim != 2 or q.shape[1] != 7 + len(names):
            raise ValueError("joint_q width must be seven plus the number of joints")
        fps = _fps(data, len(q))
    joints = q[:, [7 + names.index(name) for name in order]]
    quat = _unit(q[:, [6, 3, 4, 5]])
    np.savez(
        target,
        body_pos_w=q[:, None, :3],
        body_quat_w=quat[:, None, :],
        joint_pos=joints,
        fps=np.array([fps], dtype=np.float64),
    )
    return {
        "id": target.name,
        "input_sha256": _sha256(source),
        "sha256": _sha256(target),
        "frames": len(q),
        "fps": fps,
        "extra_dofs": len(names) - len(order),
    }


def _prepare_files(asset: Path, mjcf: Path, output: Path) -> None:
    clips = _inputs(asset)
    order = _joint_order(mjcf)
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    names = ["motions", "manifest.json", "input.npz"]
    if any(os.path.lexists(output / name) for name in names):
        raise FileExistsError("use a fresh job output directory")
    # A partial conversion must never appear as a valid, smaller motion library.
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        motions = Path(scratch) / "motions"
        motions.mkdir(mode=0o700)
        receipts = []
        for i, source in enumerate(clips, start=1):
            name = "input.npz" if len(clips) == 1 else f"motion-{i:06d}.npz"
            receipts.append(_convert(source, motions / name, order))
        report = Path(scratch) / "manifest.json"
        report.write_text(
            json.dumps(
                {
                    "robot": "rp1",
                    "dof_names": order,
                    "root_quat_format": "wxyz",
                    "mjcf_sha256": _sha256(mjcf),
                    "clips": receipts,
                },
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )
        motions.rename(output / "motions")
        if len(clips) == 1:
            os.link(output / "motions/input.npz", output / "input.npz")
        report.rename(output / "manifest.json")


def prepare(context: TaskContext) -> Invocation:
    if not re.fullmatch(r"cpu:(0|[1-9][0-9]*)", context.resource) or context.options:
        raise ValueError("prepare accepts only a CPU slot and empty options")
    single = len(_inputs(context.asset)) == 1
    mjcf = _file(context.settings["mjcf"], ".xml")
    return Invocation(
        argv=(
            sys.executable,
            "-P",
            "-m",
            "hhtools.remote.partymimic",
            "--asset",
            str(context.asset),
            "--mjcf",
            str(mjcf),
            "--output",
            str(context.output.absolute()),
        ),
        outputs=("manifest.json", "input.npz") if single else ("manifest.json",),
        environment={
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "PYTHONNOUSERSITE": "1",
            "CUDA_VISIBLE_DEVICES": "",
        },
    )


def _checkpoint(context: TaskContext, name: str) -> Path:
    value = context.settings.get("checkpoints", {}).get(name)
    if not value:
        raise ValueError("checkpoint ID is not provisioned on this worker")
    path = _file(value, ".pt")
    if path.resolve().is_relative_to(context.asset.resolve()):
        raise ValueError("trusted checkpoints must be outside the motion library")
    return path


def _gpu(
    context: TaskContext, module: str, seed: int
) -> tuple[list[str], Path, dict[str, str], str | None]:
    if not re.fullmatch(r"gpu:(0|[1-9][0-9]*)", context.resource):
        raise ValueError("PartyMimic execution requires a single reserved GPU")
    # Keep the virtualenv symlink. Resolving it could select the base installation.
    python = _file(context.settings["python"])
    if not os.access(python, os.X_OK):
        raise ValueError("PartyMimic Python is not executable")
    workdir = Path(context.settings.get("workdir", python.parent.parent))
    if not workdir.is_absolute() or not workdir.is_dir():
        raise ValueError("invalid PartyMimic workdir")
    if not context.asset.is_dir() or workdir.resolve().is_relative_to(context.asset.resolve()):
        raise ValueError("use an independent, flat PartyMimic motion library")
    files = _inputs(context.asset)
    for clip in files:
        with np.load(clip, allow_pickle=False) as data:
            p, q, j = (_numeric(data[k]) for k in ("body_pos_w", "body_quat_w", "joint_pos"))
            if (
                p.ndim != 3
                or p.shape[1] < 1
                or p.shape[2] != 3
                or q.shape != (*p.shape[:2], 4)
                or j.shape != (len(p), 28)
            ):
                raise ValueError("invalid PartyMimic RP1 motion arrays")
            _fps(data, len(p))
            if "fps" not in data:
                raise ValueError("PartyMimic requires fps")
            _unit(q[:, 0])
    args = [
        str(python),
        "-u",
        "-m",
        "partymimic." + module,
        "--robot",
        "rp1",
        "--motion_dir",
        str(context.asset),
        "--seed",
        str(seed),
    ]
    env = {
        "PYTHONPATH": str(workdir / "src") if (workdir / "src").is_dir() else "",
        "PYTHONNOUSERSITE": "1",
        "PYTHONSAFEPATH": "1",
        "PM_HOOK": "",
        "PM_HOOK_AT": "",
        "WANDB_MODE": "disabled",
    }
    return args, workdir, env, files[0].stem if len(files) == 1 else None


# b883605 uses the header to select optional columns. At start_it > 0 the
# upstream writer only appends, even when resuming into a fresh directory.
_RESUME_HEADER = (
    "iteration,wall_h,sim_steps,wm_loss,wm_err8,pi_loss,v_loss,imag_rew,pi_gradnorm,"
    "imag_survival,sim_rew,ep_len,ep_ret_norm,term_frac,it_per_s,lr,pi_lr,pi_mult,"
    "nonfinite,wm_skip,v_skip,v_sat\n"
)
_METRICS = (
    "iteration",
    "ep_ret_norm",
    "ep_len",
    "term_frac",
    "wm_loss",
    "wm_err8",
    "pi_loss",
    "v_loss",
    "it_per_s",
    "nonfinite",
    "wm_skip",
    "v_skip",
)


def _observe(csv: Path, target: int) -> tuple[float, dict[str, float]]:
    """Read a bounded tail, ignoring an in-flight partial last row."""
    try:
        with csv.open("rb") as stream:
            keys = stream.readline(4096).decode("ascii").strip().split(",")
            end = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, end - 8192))
            lines = stream.read(8192).decode("ascii").split("\n")[:-1]
    except (OSError, UnicodeError):
        return 0.0, {}
    for line in reversed(lines):
        values = line.strip().split(",")
        if len(values) != len(keys):
            continue
        row = dict(zip(keys, values, strict=True))
        try:
            step = int(row["iteration"])
            metrics = {key: float(row[key]) for key in _METRICS if key in row}
        except (ValueError, KeyError):
            continue
        if 0 <= step <= target:
            return step / target, {k: v for k, v in metrics.items() if math.isfinite(v)}
    return 0.0, {}


def train(context: TaskContext) -> Invocation:
    options = _Train.model_validate(context.options)
    if options.resume and options.init:
        raise ValueError("choose one checkpoint mode")
    if options.iterations > context.settings.get(
        "max_iterations", 12000
    ) or options.num_envs > context.settings.get("max_num_envs", 4096):
        raise ValueError("training budget exceeds worker policy")
    args, cwd, env, _ = _gpu(context, "train", options.seed)
    output = context.output.absolute()
    csv = output / "train_log.csv"
    args.extend(
        [
            "--log_dir",
            str(output),
            "--iterations",
            str(options.iterations),
            "--num_envs",
            str(options.num_envs),
            "--log_every",
            str(math.gcd(25, options.iterations)),
            "--interface",
            "joint",
            "--obs_err",
            "kp",
            "--act_lag",
            "0,0",
            "--wrist_frame",
            "world",
            "--wrist_std",
            "0",
            "--wrist_ori_kernel",
            "0",
            "--dr_solref",
            "",
            "--dr_armature",
            "",
            "--dr_damping",
            "",
            "--dr_torsion",
            "",
        ]
    )
    if options.resume:
        args.extend(["--resume", str(_checkpoint(context, options.resume))])
        output.mkdir(parents=True, exist_ok=True, mode=0o700)
        with csv.open("x", encoding="ascii") as stream:
            stream.write(_RESUME_HEADER)
    elif options.init:
        args.extend(["--init", str(_checkpoint(context, options.init))])
    return Invocation(
        argv=tuple(args),
        outputs=("train_log.csv", "last.pt", "args.json"),
        cwd=cwd,
        environment=env,
        observe=lambda: _observe(csv, options.iterations),
    )


def _export_rollout(output: Path, *, clip: str, joints: list[str]) -> None:
    """Export only pre-step simulated poses from one b883605 --record rollout."""
    with np.load(output / "replay.npz", allow_pickle=False) as data:
        names = data["names"]
        starts, lengths = data["clip_start"], data["clip_len"]
        if (
            names.shape != (1,)
            or _text(names[0]) != clip
            or starts.shape != (1,)
            or starts.dtype.kind not in "iu"
            or starts[0] != 0
            or lengths.shape != (1,)
            or lengths.dtype.kind not in "iu"
        ):
            raise ValueError("expected a recording of the assigned single clip")
        alive = data["alive"]
        if alive.ndim != 2 or alive.shape[1] != 1 or alive.dtype.kind != "b":
            raise ValueError("expected one boolean alive column")
        n = int(np.count_nonzero(alive))
        # The evaluator records S(t) before stepping, never the state after done.
        # A false-to-true transition would splice disjoint pieces of a rollout.
        if not 0 < n < int(lengths[0]) or not alive[:n, 0].all():
            raise ValueError("expected a nonempty, uninterrupted active prefix")
        frames = data["f"]
        if (
            frames.shape != alive.shape
            or frames.dtype.kind not in "iu"
            or not np.array_equal(frames[:n, 0], np.arange(n))
        ):
            raise ValueError("recorded frame indices must advance from frame zero")
        # Leave ref_* compressed. The preview is the robot's actual state.
        pose = np.empty((n, 7 + len(joints)), dtype=np.float32)
        for key, start, width in (("root_p", 0, 3), ("root_quat", 3, 4), ("q", 7, len(joints))):
            values = data[key]
            if values.shape != (len(alive), 1, width):
                raise ValueError("unexpected recorded RP1 state shape")
            block = _numeric(values[:n, 0])
            if key == "root_quat":
                block = _unit(block)[:, [1, 2, 3, 0]]  # mat_to_quat returns wxyz
            pose[:, start : start + width] = block

    with (output / "motion.npz").open("xb") as stream:
        np.savez_compressed(
            stream,
            hhtools_export="retarget_v1",
            format="npz",
            robot_name="rp1",
            retarget_backend="partymimic",
            joint_q=pose,
            dof_names=np.asarray(joints),
            root_quat_format="xyzw",
            root_coord_count=7,
            sample_rate=1 / _CONTROL_DT,
            fps=1 / _CONTROL_DT,
        )


def evaluate(context: TaskContext) -> Invocation:
    options = _Evaluate.model_validate(context.options)
    checkpoint = _checkpoint(context, options.checkpoint)
    args, cwd, env, single_clip = _gpu(context, "evaluate", options.seed)
    output = context.output.absolute()
    args.extend(
        [
            "--run_dir",
            str(output),
            "--ckpt",
            str(checkpoint),
            "--out",
            str(output / "evaluation.json"),
        ]
    )
    outputs = ["evaluation.json"]
    finalize = None
    if options.record:
        outputs.append("replay.npz")
        args.extend(["--record", str(output / "replay.npz")])
        if single_clip is not None and context.settings.get("mjcf") is not None:
            joints = _joint_order(Path(context.settings["mjcf"]))
            finalize = partial(_export_rollout, clip=single_clip, joints=joints)
            outputs.append("motion.npz")
    return Invocation(
        argv=tuple(args), outputs=tuple(outputs), cwd=cwd, environment=env, finalize=finalize
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare HHTools RP1 clips for PartyMimic")
    parser.add_argument("--asset", type=Path, required=True)
    parser.add_argument("--mjcf", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    _prepare_files(args.asset.absolute(), args.mjcf.absolute(), args.output.absolute())


if __name__ == "__main__":
    main()
