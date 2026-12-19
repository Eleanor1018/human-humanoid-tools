"""Stable import surface for external solver distributions."""

from hhtools.retarget.plugins import (
    API_VERSION,
    ENTRY_POINT_GROUP,
    BodyStep,
    OfflineSolver,
    PluginError,
    SolverPlugin,
    StreamContext,
    StreamingSolver,
    create_stream,
    get_plugin,
    list_plugins,
    require_remote_backend,
    run_offline,
)

__all__ = [
    "API_VERSION",
    "ENTRY_POINT_GROUP",
    "BodyStep",
    "OfflineSolver",
    "PluginError",
    "SolverPlugin",
    "StreamContext",
    "StreamingSolver",
    "create_stream",
    "get_plugin",
    "list_plugins",
    "require_remote_backend",
    "run_offline",
]
