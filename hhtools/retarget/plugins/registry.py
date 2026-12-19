"""Resolve trusted solver IDs through Python package metadata, never request paths."""

from __future__ import annotations

import os
import re
from importlib import metadata, util
from pathlib import Path
from typing import Any

from .api import API_VERSION, ENTRY_POINT_GROUP, PluginError, SolverPlugin, StreamContext

_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_MODES = ("full", "five_point", "four_point")
_RESERVED = frozenset({"newton", "interaction_mesh", "frax", "auto"})


def _frax(ctx: StreamContext):
    from hhtools.retarget.teleop.locomotion import TeleopLocomotionSolver

    return TeleopLocomotionSolver(ctx.robot, ctx.config, locked_hand_joints=ctx.locked_hand_joints)


def _builtin() -> SolverPlugin:
    try:
        version = metadata.version("frax")
    except metadata.PackageNotFoundError:
        version = "unknown"
    return SolverPlugin(
        "frax",
        "FRAX teleoperation",
        version,
        API_VERSION,
        stream_factory=_frax,
        modes=_MODES,
        supports_hands=True,
        dependencies=("frax", "jax", "elastiqp", "mujoco", "yourdfpy"),
    )


def _allowed() -> set[str]:
    names = os.environ.get("HHTOOLS_ALLOWED_SOLVER_PLUGINS", "").split(",")
    return {"frax", *(n.strip() for n in names if _ID.fullmatch(n.strip()))}


def check_id(name: str) -> str:
    if not isinstance(name, str) or not _ID.fullmatch(name):
        raise PluginError("invalid solver ID (expected a lowercase name)")
    return name


def require_remote_backend(backend: str) -> str:
    """Apply server policy before discovery or loading any third-party Python."""

    if check_id(backend) not in _allowed():
        raise PluginError("solver is not enabled by the server administrator")
    return backend


def _discover() -> dict[str, list[metadata.EntryPoint]]:
    entries: dict[str, list[metadata.EntryPoint]] = {}
    for ep in metadata.entry_points(group=ENTRY_POINT_GROUP):
        if _ID.fullmatch(ep.name) and ep.name not in _RESERVED:
            entries.setdefault(ep.name, []).append(ep)
    return entries


def _load(name: str, entries: list[metadata.EntryPoint]) -> SolverPlugin:
    if name == "frax":
        return _builtin()
    if len(entries) != 1:
        raise PluginError(f"{'duplicate' if entries else 'unknown'} solver ID {name!r}")
    try:
        plugin = entries[0].load()
    except (Exception, SystemExit) as exc:
        raise PluginError(f"cannot load solver {name!r} ({type(exc).__name__})") from exc
    if not isinstance(plugin, SolverPlugin) or plugin.id != name:
        raise PluginError(f"invalid solver descriptor for {name!r}")
    if type(plugin.api_version) is not int or plugin.api_version != API_VERSION:
        raise PluginError(f"incompatible plugin API for {name!r}, expected v{API_VERSION}")
    for field in (plugin.version, plugin.label):
        if not isinstance(field, str) or not field.strip():
            raise PluginError(f"invalid version or label for {name!r}")
    for names in (
        plugin.modes,
        plugin.dependencies,
        plugin.skeletons,
        plugin.robots,
        plugin.urdf_stems,
    ):
        if not isinstance(names, tuple) or not all(isinstance(s, str) and s for s in names):
            raise PluginError(f"invalid capability list for {name!r}")
    if not all(dep.isidentifier() for dep in plugin.dependencies):
        raise PluginError(f"dependencies of {name!r} must be top-level import names")
    if plugin.stream_factory is None and plugin.offline is None:
        raise PluginError(f"solver {name!r} has no implementation")
    for fn in (plugin.stream_factory, plugin.offline, plugin.probe, plugin.validate_motion):
        if fn is not None and not callable(fn):
            raise PluginError(f"invalid solver entry point for {name!r}")
    capabilities = (plugin.supports_hands, plugin.supports_objects, plugin.supports_terrain)
    if any(type(value) is not bool for value in capabilities):
        raise PluginError(f"invalid capability flags for {name!r}")
    if (plugin.supports_objects or plugin.supports_terrain) and plugin.offline is None:
        raise PluginError(f"scene support requires an offline solver for {name!r}")
    if plugin.stream_factory and (not plugin.modes or set(plugin.modes).difference(_MODES)):
        raise PluginError(f"invalid streaming modes for {name!r}")
    return plugin


def _reason(plugin: SolverPlugin) -> str | None:
    try:
        missing = [dep for dep in plugin.dependencies if util.find_spec(dep) is None]
        if missing:
            return "missing dependencies: " + ", ".join(missing)
        if plugin.probe:
            reason = plugin.probe()
            if reason is not None and (not isinstance(reason, str) or not reason):
                raise PluginError("invalid probe result")
            return reason
    except (Exception, SystemExit) as exc:
        return f"dependency probe failed ({type(exc).__name__})"
    return None


def list_plugins(*, remote: bool = False) -> list[dict[str, Any]]:
    """List descriptors, isolating failed imports. Only allowlisted IDs are loaded remotely."""

    entries = _discover()
    rows = []
    for name in ["frax", *sorted(entries)]:
        if remote and name not in _allowed():
            continue
        row: dict[str, Any] = {"id": name, "builtin": name == "frax"}
        try:
            plugin = _load(name, entries.get(name, []))
            reason = _reason(plugin)
            row.update(
                label=plugin.label,
                version=plugin.version,
                api_version=plugin.api_version,
                stream=plugin.stream_factory is not None,
                offline=plugin.offline is not None,
                modes=list(plugin.modes),
                robots=list(plugin.robots),
                urdf_stems=list(plugin.urdf_stems),
                skeletons=list(plugin.skeletons),
                hands=plugin.supports_hands,
                objects=plugin.supports_objects,
                terrain=plugin.supports_terrain,
                available=reason is None,
                reason=reason,
            )
        except PluginError as exc:
            row.update(available=False, reason=str(exc))
        rows.append(row)
    return rows


def get_plugin(name: str, *, remote: bool = False) -> SolverPlugin:
    check_id(name)
    if remote:
        require_remote_backend(name)
    plugin = _load(name, [] if name == "frax" else _discover().get(name, []))
    if reason := _reason(plugin):
        raise PluginError(f"{name}: {reason}")
    return plugin


def check_target(
    plugin: SolverPlugin, robot: str, skeleton: str, *, urdf_path: Path | None = None
) -> None:
    if (
        (plugin.robots or plugin.urdf_stems)
        and robot not in plugin.robots
        and (not urdf_path or Path(urdf_path).stem not in plugin.urdf_stems)
    ):
        accepted = [*plugin.robots, *(f"{name}.urdf" for name in plugin.urdf_stems)]
        raise PluginError(f"{plugin.id} requires one of these robots: {', '.join(accepted)}")
    if plugin.skeletons and skeleton not in plugin.skeletons:
        raise PluginError(f"{plugin.id} requires a skeleton: {', '.join(plugin.skeletons)}")
