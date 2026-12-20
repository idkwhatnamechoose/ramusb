"""RAM backed storage device."""

from __future__ import annotations

import mmap

from ..errors import BackendError, StorageError
from ..sizing import format_size
from .base import BLOCK_SIZE, StorageDevice


class MemoryDevice(StorageDevice):
    """Anonymous ``mmap`` region used as a sparse RAM block device.

    Using ``mmap`` instead of ``bytearray`` means pages are only committed when
    they are actually written, which matters when the user selects a volume
    close to the amount of free memory.
    """

    def __init__(self, size: int, block_size: int = BLOCK_SIZE) -> None:
        if size <= 0:
            raise BackendError("размер RAM-устройства должен быть больше нуля")
        self.block_size = block_size
        self._size = int(size)
        try:
            self._mm = mmap.mmap(-1, self._size)
        except (OSError, ValueError) as exc:
            raise BackendError(
                "не удалось выделить %s оперативной памяти: %s"
                % (format_size(self._size), exc)
            ) from exc

    @property
    def size(self) -> int:
        return self._size

    def _check_range(self, offset: int, length: int) -> None:
        if offset < 0 or length < 0 or offset + length > self._size:
            raise StorageError(
                "выход за границы RAM-устройства (%d+%d > %d)"
                % (offset, length, self._size)
            )

    def read(self, offset: int, length: int) -> bytes:
        self._check_range(offset, length)
        if length == 0:
            return b""
        return bytes(self._mm[offset : offset + length])

    def write(self, offset: int, data: bytes) -> None:
        self._check_range(offset, len(data))
        if data:
            self._mm[offset : offset + len(data)] = data

    def close(self) -> None:
        if not self._mm.closed:
            self._mm.close()
