import os

import pytest

from ramusb.errors import BackendError, StorageError
from ramusb.vram.base import VramAllocator, VramBuffer
from ramusb.vram.device import VramDevice

MiB = 1024 * 1024


class FakeBuffer(VramBuffer):
    def __init__(self, size):
        self._size = size
        self.data = bytearray(size)
        self.closed = False

    @property
    def size(self):
        return self._size

    def read(self, length, offset=0):
        assert not self.closed
        assert 0 <= offset and offset + length <= self._size
        return bytes(self.data[offset : offset + length])

    def write(self, data, offset=0):
        assert not self.closed
        assert 0 <= offset and offset + len(data) <= self._size
        self.data[offset : offset + len(data)] = data

    def close(self):
        self.closed = True


class FakeAllocator(VramAllocator):
    provider = "fake"
    device_name = "Fake GPU"

    def __init__(self, total=8 * MiB, max_alloc=2 * MiB, fail_at=None):
        self._total = total
        self._free = total
        self._max_alloc = max_alloc
        self.fail_at = fail_at
        self.buffers = []
        self.closed = False

    @property
    def total_bytes(self):
        return self._total

    @property
    def free_bytes(self):
        return self._free

    @property
    def max_alloc_bytes(self):
        return self._max_alloc

    def allocate(self, size):
        if self.closed:
            raise BackendError("allocator closed")
        if self.fail_at is not None and len(self.buffers) == self.fail_at:
            raise BackendError("out of memory")
        if size > self._max_alloc:
            raise BackendError("too large for a single allocation")
        if size > self._free:
            raise BackendError("out of memory")
        buffer = FakeBuffer(size)
        self.buffers.append(buffer)
        self._free -= size
        return buffer

    def close(self):
        self.closed = True


def test_eager_allocation():
    allocator = FakeAllocator()
    device = VramDevice(allocator, 3 * MiB, segment_size=MiB)
    assert len(allocator.buffers) == 3
    assert device.size == 3 * MiB
    assert device.reserved_bytes == 3 * MiB


def test_read_write_across_segments():
    allocator = FakeAllocator()
    device = VramDevice(allocator, 3 * MiB, segment_size=MiB)
    payload = bytes(range(256)) * (MiB // 256 + 1000)
    device.write(0, payload)
    assert device.read(0, len(payload)) == payload
    # crossing a segment boundary
    offset = MiB - 1000
    chunk = device.read(offset, 2000)
    assert chunk == payload[offset : offset + 2000]


def test_unwritten_reads_are_zero():
    allocator = FakeAllocator()
    device = VramDevice(allocator, 2 * MiB, segment_size=MiB, lazy=True)
    assert device.read(0, 4096) == b"\0" * 4096
    assert allocator.buffers == []


def test_lazy_allocation():
    allocator = FakeAllocator()
    device = VramDevice(allocator, 3 * MiB, segment_size=MiB, lazy=True)
    assert allocator.buffers == []
    device.write(2 * MiB - 2, b"hello")
    # the write crosses the boundary between segments 1 and 2
    assert len(allocator.buffers) == 2
    assert device.read(2 * MiB - 2, 5) == b"hello"
    assert device.read(0, 4) == b"\0" * 4
    assert len(allocator.buffers) == 2


def test_segment_limited_by_max_alloc():
    allocator = FakeAllocator(max_alloc=MiB + MiB // 2)
    device = VramDevice(allocator, 3 * MiB, segment_size=2 * MiB)
    assert device.segment_size == MiB + MiB // 2
    assert len(allocator.buffers) == 2


def test_allocation_failure_cleanup():
    allocator = FakeAllocator(fail_at=1)
    with pytest.raises(StorageError) as error:
        VramDevice(allocator, 3 * MiB, segment_size=MiB)
    assert error.value.errno == 28
    assert allocator.closed
    assert all(buffer.closed for buffer in allocator.buffers)


def test_close_releases_everything():
    allocator = FakeAllocator()
    device = VramDevice(allocator, 2 * MiB, segment_size=MiB)
    device.close()
    assert allocator.closed
    assert all(buffer.closed for buffer in allocator.buffers)


def test_bounds():
    allocator = FakeAllocator()
    device = VramDevice(allocator, 2 * MiB, segment_size=MiB)
    with pytest.raises(StorageError):
        device.read(2 * MiB, 1)
    with pytest.raises(StorageError):
        device.write(-1, b"x")
    device.close()


def test_size_alignment():
    allocator = FakeAllocator()
    device = VramDevice(allocator, 100_000)
    assert device.size == 65536


def test_volume_on_vram_device():
    from ramusb.volume import Volume

    allocator = FakeAllocator()
    device = VramDevice(allocator, 4 * MiB, segment_size=MiB)
    volume = Volume(device)
    node = volume.create(1, "file")
    payload = os.urandom(3 * MiB)
    volume.write(node.ino, 0, payload)
    assert volume.read(node.ino, 0, len(payload)) == payload
    # only the touched blocks are backed by VRAM, the rest is sparse
    assert len(volume.get(node.ino).blocks) == 48
    volume.truncate(node.ino, 0)
    assert volume.free_blocks == volume.total_blocks
    volume.close()
    assert allocator.closed
