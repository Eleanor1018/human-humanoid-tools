"""Public solver plugin SDK. Importing it never discovers or imports native backends."""

from .api import (
    API_VERSION,
    ENTRY_POINT_GROUP,
    BodyStep,
    OfflineSolver,
    PluginError,
    SolverPlugin,
    StreamContext,
    StreamingSolver,
)
from .registry import get_plugin, list_plugins, require_remote_backend
from .runtime import create_stream, run_offline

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
