"""Optional MuJoCo replay via WebRTC. Install the rtc extra to enable this package."""

from .router import create_rtc_router
from .scene import Scene

__all__ = ["Scene", "create_rtc_router"]
