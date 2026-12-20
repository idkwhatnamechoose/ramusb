"""VRAM (GPU memory) providers and the VRAM backed storage device."""

from .base import VramAllocator, VramBuffer, VramUnavailable, open_allocator
from .device import VramDevice

__all__ = [
    "VramAllocator",
    "VramBuffer",
    "VramDevice",
    "VramUnavailable",
    "open_allocator",
]
