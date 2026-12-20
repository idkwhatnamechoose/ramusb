"""A sparse block device backed by GPU memory."""

from __future__ import annotations

from typing import Dict, Optional

from ..devices.base import BLOCK_SIZE, StorageDevice
from ..errors import BackendError, StorageError
from ..sizing import format_size
from .base import VramAllocator, VramBuffer

DEFAULT_SEGMENT_SIZE = 64 * 1024 * 1024


class VramDevice(StorageDevice):
    """Store blocks in VRAM, split into driver friendly segments.

    A single ``cl_mem``/``cudaMalloc`` buffer can be limited (OpenCL exposes
    ``CL_DEVICE_MAX_MEM_ALLOC_SIZE``), so the volume is divided into segments.
    Segments are allocated eagerly by default: if the user asked for 4 GiB of
    VRAM, those 4 GiB are reserved up front and cannot be stolen by another
    process.  ``lazy=True`` allocates on first write instead.
    """

    def __init__(
        self,
        allocator: VramAllocator,
        size: int,
        *,
        block_size: int = BLOCK_SIZE,
        segment_size: Optional[int] = None,
        lazy: bool = False,
    ) -> None:
        if size <= 0:
            raise BackendError("размер VRAM-устройства должен быть больше нуля")
        self.allocator = allocator
        self.block_size = block_size
        self._size = size - (size % block_size)
        if self._size <= 0:
            raise BackendError("размер VRAM-устройства меньше одного блока")

        max_alloc = int(allocator.max_alloc_bytes or 0)
        if max_alloc < block_size:
            raise BackendError(
                "драйвер GPU не позволяет выделить даже один блок %s"
                % format_size(block_size)
            )

        wanted = segment_size or DEFAULT_SEGMENT_SIZE
        seg = min(wanted, max_alloc, self._size)
        seg = seg - (seg % block_size)
        if seg < block_size:  # pragma: no cover - guarded above
            seg = block_size
        self.segment_size = seg
        self._segment_count = (self._size + seg - 1) // seg
        self._lazy = bool(lazy)
        self._buffers: Dict[int, VramBuffer] = {}
        self._closed = False

        if not self._lazy:
            try:
                for index in range(self._segment_count):
                    self._buffers[index] = self._allocate_segment(index)
            except Exception:
                self._release_buffers()
                self.allocator.close()
                raise

    @property
    def size(self) -> int:
        return self._size

    @property
    def reserved_bytes(self) -> int:
        return sum(buffer.size for buffer in self._buffers.values())

    def _segment_length(self, index: int) -> int:
        start = index * self.segment_size
        return min(self.segment_size, self._size - start)

    def _allocate_segment(self, index: int) -> VramBuffer:
        length = self._segment_length(index)
        try:
            return self.allocator.allocate(length)
        except BackendError as exc:
            free = self.allocator.free_bytes
            raise StorageError(
                "не удалось выделить %s в VRAM: %s (свободно: %s)"
                % (format_size(length), exc, format_size(free)),
                errno=28,  # ENOSPC
            ) from exc

    def _buffer_for_write(self, index: int) -> VramBuffer:
        buffer = self._buffers.get(index)
        if buffer is None:
            buffer = self._allocate_segment(index)
            self._buffers[index] = buffer
        return buffer

    def _check_range(self, offset: int, length: int) -> None:
        if offset < 0 or length < 0 or offset + length > self._size:
            raise StorageError(
                "выход за границы VRAM-устройства (%d+%d > %d)"
                % (offset, length, self._size)
            )

    def read(self, offset: int, length: int) -> bytes:
        self._check_range(offset, length)
        if length == 0:
            return b""
        chunks = []
        position = offset
        remaining = length
        while remaining > 0:
            index = position // self.segment_size
            part_offset = position - index * self.segment_size
            part_length = min(remaining, self.segment_size - part_offset)
            buffer = self._buffers.get(index)
            if buffer is None:
                chunks.append(b"\0" * part_length)
            else:
                chunks.append(buffer.read(part_length, part_offset))
            position += part_length
            remaining -= part_length
        return b"".join(chunks)

    def write(self, offset: int, data: bytes) -> None:
        self._check_range(offset, len(data))
        if not data:
            return
        position = offset
        view = memoryview(data)
        while position < offset + len(data):
            index = position // self.segment_size
            part_offset = position - index * self.segment_size
            part_length = min(
                offset + len(data) - position, self.segment_size - part_offset
            )
            buffer = self._buffer_for_write(index)
            buffer.write(
                view[position - offset : position - offset + part_length], part_offset
            )
            position += part_length

    def _release_buffers(self) -> None:
        errors = []
        for index in sorted(self._buffers, reverse=True):
            try:
                self._buffers[index].close()
            except Exception as exc:  # pragma: no cover - shutdown best effort
                errors.append(str(exc))
        self._buffers.clear()
        if errors:  # pragma: no cover
            raise StorageError("ошибка освобождения VRAM: " + "; ".join(errors))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._release_buffers()
        finally:
            self.allocator.close()
