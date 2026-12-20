"""Small, trusted worker extension point. Client data never selects a module or executable."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class TaskContext:
    asset: Path
    output: Path
    options: dict[str, Any]
    settings: dict[str, Any]
    resource: str


@dataclass(frozen=True)
class Invocation:
    """A fixed argument vector. Outputs are leaf names relative to the job directory."""

    argv: tuple[str, ...]
    outputs: tuple[str, ...]
    cwd: Path | None = None
    environment: dict[str, str] = field(default_factory=dict)
    observe: Callable[[], tuple[float, dict[str, float]]] | None = None
    finalize: Callable[[Path], None] | None = None


Task = Callable[[TaskContext], Invocation]


def task_manifest(task: Task, settings: dict[str, Any]):
    """Get an adapter's effective contract without exposing worker settings."""
    from .models import Manifest

    contract = getattr(task, "manifest", None)
    return Manifest.model_validate(contract(settings) if callable(contract) else contract)


def resolve_task(kind: str) -> Task:
    """Resolve only a kind explicitly installed AND enabled by a worker operator."""
    if kind in {"train", "evaluate", "prepare"}:
        from . import partymimic

        return getattr(partymimic, kind)
    if kind in {"retarget", "inspect"}:
        from . import motions

        return getattr(motions, kind)
    matches = list(entry_points(group="hhtools.tasks.v1", name=kind))
    if len(matches) != 1:
        raise ValueError(f"expected one registered task named {kind!r}")
    task = matches[0].load()
    if not callable(task):
        raise TypeError(f"task {kind!r} is not callable")
    return task
