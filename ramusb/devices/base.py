"""Common interface for block storage backends."""

from __future__ import annotations

from abc import ABC, abstractmethod

#: Logical block size used by :class:`ramusb.volume.Volume`.  64 KiB keeps the
#: number of VRAM allocations small while staying friendly to file I/O.
BLOCK_SIZE = 64 * 1024


class StorageDevice(ABC):
    """A fixed-size, randomly addressable block device.

    Devices store raw bytes; sparseness is handled one layer above by
    :class:`ramusb.volume.Volume` (which only touches blocks belonging to files).
    ``read``/``write`` are always called with offsets and lengths aligned to
    :attr:`block_size`, except for the final partial block of the device.
    """

    #: Preferred block size for this device.
    block_size: int = BLOCK_SIZE

    @property
    @abstractmethod
    def size(self) -> int:
        """Total capacity in bytes."""

    @abstractmethod
    def read(self, offset: int, length: int) -> bytes:
        """Read ``length`` bytes at ``offset`` (zero filled beyond written data)."""

    @abstractmethod
    def write(self, offset: int, data: bytes) -> None:
        """Write ``data`` at ``offset``."""

    @abstractmethod
    def close(self) -> None:
        """Release the underlying resources."""

    def __enter__(self) -> "StorageDevice":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<%s size=%d>" % (type(self).__name__, self.size)
