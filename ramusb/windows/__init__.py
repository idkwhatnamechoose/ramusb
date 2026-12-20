"""Windows support: WinFsp backed volumes and drive-letter mounting."""

from __future__ import annotations

from .winfsp import WinFspServer, winfsp_available

__all__ = ["WinFspServer", "winfsp_available"]
