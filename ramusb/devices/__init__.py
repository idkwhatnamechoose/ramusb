"""Storage devices used as the backing store of a :class:`ramusb.volume.Volume`."""

from .base import BLOCK_SIZE, StorageDevice
from .memory import MemoryDevice

__all__ = ["BLOCK_SIZE", "StorageDevice", "MemoryDevice"]
