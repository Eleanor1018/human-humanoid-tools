"""Worker adapters for a separately installed SuperMimic-Reproduced G1 environment."""

from __future__ import annotations

import json
import math
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from hhtools.remote.tasks import Invocation, TaskContext


def _python(ctx: TaskContext) -> str:
    path = Path(ctx.settings["python"])
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("expected the dedicated trainer interpreter")
    return str(path)


def prepare(ctx: TaskContext) -> Invocation:
    from hhtools.remote.tasks import Invocation

    if ctx.options or not ctx.resource.startswith("cpu:") or not ctx.asset.is_file():
        raise ValueError("register a single G1 motion on CPU")
    return Invocation(
        (
            _python(ctx),
            "-I",
            str(Path(__file__).resolve()),
            "convert",
            str(ctx.asset),
            str(ctx.output / "input.npz"),
        ),
        ("input.npz",),
    )


def convert(source: Path, target: Path) -> None:
    from supermimic.data.motion_convert import (
        G1_JOINT_NAMES,
        forward_kinematics,
        load_g1_model,
        resample_motion,
    )

    with np.load(source, allow_pickle=False) as data:
        labels = data["dof_names"].tolist()
        q = data["joint_q"]
        fps = float(data["sample_rate" if "sample_rate" in data else "fps"].item())
        if (
            data["root_quat_format"].item() != "xyzw"
            or len(labels) != 29
            or set(labels) != set(G1_JOINT_NAMES)
            or q.shape != (len(q), 36)
            or len(q) < 2
            or not 1 <= fps <= 1000
            or (len(q) - 1) * 50 / fps > 300000
            or q.dtype.kind != "f"
            or not np.isfinite(q).all()
            or not np.allclose(np.linalg.norm(q[:, 3:7], axis=1), 1, atol=0.001)
        ):
            raise ValueError("expected a finite 29-joint G1 clip, xyzw")
    ordered = q[:, [*range(7), *(7 + labels.index(name) for name in G1_JOINT_NAMES)]]
    motion = resample_motion(ordered, fps, 50.0)
    if motion.num_frames < 9:
        raise ValueError("too short for eight world-model transitions")
    bodies = forward_kinematics(load_g1_model(), motion)
    with target.open("xb") as stream:
        np.savez(
            stream,
            fps=np.array([50], np.float32),
            joint_names=G1_JOINT_NAMES,
            body_names=bodies.body_names,
            joint_pos=motion.joint_pos.astype(np.float32),
            joint_vel=motion.joint_vel.astype(np.float32),
            body_pos_w=bodies.pos_w.astype(np.float32),
            body_quat_w=bodies.quat_w.astype(np.float32),
            body_lin_vel_w=bodies.lin_vel_w.astype(np.float32),
            body_ang_vel_w=bodies.ang_vel_w.astype(np.float32),
        )


def _library(folder: Path) -> None:
    from supermimic.data.motion_convert import G1_JOINT_NAMES, load_g1_model

    model = load_g1_model()
    names = [model.body(i).name for i in range(1, model.nbody)]
    motions = sorted(folder.glob("*.npz"))
    if not motions:
        raise ValueError("empty training library")
    for path in motions:
        if path.is_symlink() or not path.is_file():
            raise ValueError("expected a regular clip")
        with np.load(path, allow_pickle=False) as data:
            if (
                data["fps"].item() != 50
                or data["body_names"].tolist() != names
                or tuple(data["joint_names"].tolist()) != tuple(G1_JOINT_NAMES)
            ):
                raise ValueError("incorrect model, joint order or fps")
            n = len(data["joint_pos"])
            for key, shape in {
                "joint_pos": (29,),
                "joint_vel": (29,),
                "body_pos_w": (len(names), 3),
                "body_quat_w": (len(names), 4),
                "body_lin_vel_w": (len(names), 3),
                "body_ang_vel_w": (len(names), 3),
            }.items():
                a = data[key]
                if (
                    n < 9
                    or a.shape != (n, *shape)
                    or a.dtype.kind != "f"
                    or not np.isfinite(a).all()
                    or (
                        key == "body_quat_w"
                        and not np.allclose(np.linalg.norm(a, axis=2), 1, atol=0.001)
                    )
                ):
                    raise ValueError("invalid body or joint data")


def _verify(folder: Path, target: int) -> None:
    config = json.loads((folder / "config.json").read_text())
    if config["schedule"]["total_iterations"] != target:
        raise ValueError("trainer budget mismatch")
    with (folder / "worker.log").open(errors="replace") as log:
        for line in log:
            if re.search(rf"\bit {target} \| .*?\| updates [1-9]\d* \|", line):
                return
    raise ValueError("no final update reported")


def train(ctx: TaskContext) -> Invocation:
    from hhtools.remote.tasks import Invocation

    if (
        not ctx.resource.startswith("gpu:")
        or not ctx.asset.is_dir()
        or ctx.asset.is_symlink()
        or ctx.options.keys() - {"iterations", "num_envs", "seed"}
    ):
        raise ValueError("expected a G1 library and an assigned GPU")

    budget = _contract(ctx.settings)["options"]["properties"]

    def option(key: str) -> int:
        limit = budget[key]
        v = ctx.options.get(key, limit["default"])
        if type(v) is not int or not limit["minimum"] <= v <= limit["maximum"]:
            raise ValueError("invalid budget")
        return v

    steps = option("iterations")
    envs = option("num_envs")
    seed = option("seed")
    return Invocation(
        (
            _python(ctx),
            "-I",
            "-u",
            str(Path(__file__).resolve()),
            "train",
            str(ctx.asset),
            "--device",
            "cuda:0",
            "--log-root",
            str(ctx.output.parent),
            "--run-name",
            ctx.output.name,
            "--seed",
            str(seed),
            "--env.num-envs",
            str(envs),
            "--schedule.total-iterations",
            str(steps),
            "--schedule.log-interval",
            str(math.gcd(10, steps)),
        ),
        ("config.json", "ckpt_latest.pt"),
        finalize=lambda folder: _verify(folder, steps),
    )


prepare.manifest = {
    "title": "SuperMimic G1 preparation",
    "version": "1.0.0",
    "resource": "cpu",
    "input_format": "robot.v1",
    "outputs": {"input.npz": "supermimic.g1"},
    "options": {"type": "object", "additionalProperties": False},
}


def _contract(settings):
    contract = {
        "title": "SuperMimic-Reproduced G1",
        "version": "1.0.0",
        "resource": "gpu",
        "input_format": "supermimic.g1",
        "outputs": {"ckpt_latest.pt": "supermimic.weights", "config.json": "config"},
        "options": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "iterations": {"type": "integer", "minimum": 50, "maximum": 12000, "default": 1500},
                "num_envs": {"type": "integer", "minimum": 1, "maximum": 4096, "default": 1024},
                "seed": {"type": "integer", "minimum": 0, "maximum": 2147483647, "default": 0},
            },
        },
    }

    for key, spec in contract["options"]["properties"].items():
        value = settings.get("max_" + key, spec["maximum"])
        if type(value) is not int or value < spec["minimum"]:
            raise ValueError("invalid training limit")
        spec["maximum"] = min(value, spec["maximum"])
        spec["default"] = min(value, spec["default"])
    return contract


train.manifest = _contract


if __name__ == "__main__":
    if sys.argv[1] == "convert":
        convert(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1] == "train":
        _library(Path(sys.argv[2]))
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-I",
                "-u",
                "-m",
                "supermimic.scripts.train",
                "--data.npz-dir",
                *sys.argv[2:],
            ],
        )
    else:
        raise SystemExit("unknown operation")
