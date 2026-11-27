"""Unofficial scoped MCP and CLI access to official-client sync directories."""
from __future__ import annotations

from .core import AccessError, DriveAccess, load_config

__version__ = "0.2.0a1"
__all__ = ["__version__", "AccessError", "DriveAccess", "load_config"]
