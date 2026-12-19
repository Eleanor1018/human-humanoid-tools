"""Local admission on a slot assigned by the operator or cluster scheduler."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Allocation(BaseModel):
    """A GPU allocation is explicit. Observing an idle card never grants access."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    gpu_uuid: str = Field(pattern=r"^GPU-[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
    min_free_mib: int = Field(default=8192, ge=1)
    max_used_mib: int = Field(default=256, ge=0)


def _query(index: str, query: str) -> str:
    return subprocess.run(
        ["nvidia-smi", "-i", index, query, "--format=csv,noheader,nounits"],
        capture_output=True,
        check=True,
        text=True,
        timeout=5,
    ).stdout.strip()


def available(allocation: Allocation, index: str) -> bool:
    """Check identities and activity independently of our own cooperative slot lock."""
    try:
        uuid, free, used, busy = _query(
            index, "--query-gpu=uuid,memory.free,memory.used,utilization.gpu"
        ).split(", ")
        return (
            uuid == allocation.gpu_uuid
            and int(free) >= allocation.min_free_mib
            and int(used) <= allocation.max_used_mib
            and int(busy) == 0
            and not _query(index, "--query-compute-apps=pid")
        )
    except (ValueError, OSError, subprocess.SubprocessError):
        return False


def has_space(root: Path, floor_bytes: int) -> bool:
    try:
        return shutil.disk_usage(root).free >= floor_bytes
    except OSError:
        return False


def admit(root: Path, floor_bytes: int, resource: str, allocation: Allocation | None) -> bool:
    if not has_space(root, floor_bytes):
        return False
    if allocation is None:
        return resource.startswith("cpu:")
    index = resource.split(":")[1]
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is not None and not {index, allocation.gpu_uuid}.intersection(visible.split(",")):
        return False
    for sample in range(3):
        if sample:
            time.sleep(1)
        if not available(allocation, index):
            return False
    return True
