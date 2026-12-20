"""FUSE integration for the VRAM storage path using a fake GPU allocator."""

import os
import threading
import time

import pytest

from ramusb.devices.base import BLOCK_SIZE
from ramusb.fuse.server import FuseServer, fuse_available
from ramusb.mounts import is_mounted, unmount
from ramusb.volume import Volume
from ramusb.vram import VramDevice
from ramusb.vram.base import VramAllocator, VramBuffer

pytestmark = pytest.mark.skipif(
    not fuse_available()[0], reason="FUSE недоступен в этом окружении"
)


class FakeBuffer(VramBuffer):
    def __init__(self, size):
        self._size = size
        self.data = bytearray(size)
        self.closed = False

    @property
    def size(self):
        return self._size

    def read(self, length, offset=0):
        return bytes(self.data[offset : offset + length])

    def write(self, data, offset=0):
        self.data[offset : offset + len(data)] = data

    def close(self):
        self.closed = True


class FakeAllocator(VramAllocator):
    provider = "fake"
    device_name = "Fake GPU"

    def __init__(self, total=8 * 1024 * 1024, max_alloc=2 * 1024 * 1024):
        self.total = total
        self.free = total
        self.max_alloc = max_alloc
        self.buffers = []
        self.closed = False

    @property
    def total_bytes(self):
        return self.total

    @property
    def free_bytes(self):
        return self.free

    @property
    def max_alloc_bytes(self):
        return self.max_alloc

    def allocate(self, size):
        buffer = FakeBuffer(size)
        self.buffers.append(buffer)
        self.free -= size
        return buffer

    def close(self):
        self.closed = True


def test_vram_volume_over_fuse(tmp_path):
    mountpoint = tmp_path / "vram-mnt"
    mountpoint.mkdir()
    allocator = FakeAllocator()
    device = VramDevice(allocator, 4 * 1024 * 1024, segment_size=1024 * 1024, lazy=True)
    volume = Volume(device, uid=os.getuid(), gid=os.getgid())
    server = FuseServer(volume, str(mountpoint), fsname="ramusb-vram", force=True)
    server.start()
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    try:
        payload = os.urandom(1024 * 1024 + 123)
        path = os.path.join(str(mountpoint), "file.bin")
        with open(path, "wb") as handle:
            handle.write(payload)
        with open(path, "rb") as handle:
            assert handle.read() == payload
        assert os.statvfs(str(mountpoint)).f_bsize == BLOCK_SIZE
        assert allocator.buffers, "данные должны попасть в VRAM"
    finally:
        try:
            server.unmount()
        except Exception:
            if is_mounted(str(mountpoint)):
                unmount(str(mountpoint), lazy=True)
        thread.join(timeout=10)
        volume.close()
    assert allocator.closed
    assert all(buffer.closed for buffer in allocator.buffers)


def test_open_vram_session(tmp_path, monkeypatch):
    from ramusb import session
    from ramusb.detect import Pool

    monkeypatch.setattr(
        session, "open_allocator", lambda provider, index: FakeAllocator()
    )
    monkeypatch.setattr(session, "fuse_available", lambda: (True, "test"))
    mountpoint = tmp_path / "session-mnt"
    pool = Pool("vram", 0, "Fake GPU", 8 * 1024 * 1024, 8 * 1024 * 1024, "test")
    mounted = session.open_vram(pool, 4 * 1024 * 1024, str(mountpoint), lazy=True)
    thread = threading.Thread(target=mounted.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                os.listdir(mounted.path)
                break
            except OSError:
                time.sleep(0.02)
        path = os.path.join(mounted.path, "hello")
        with open(path, "wb") as handle:
            handle.write(b"vram data")
        with open(path, "rb") as handle:
            assert handle.read() == b"vram data"
        assert "fake" in mounted.detail
    finally:
        try:
            mounted.server.unmount()
        except Exception:
            if is_mounted(mounted.path):
                unmount(mounted.path, lazy=True)
        thread.join(timeout=10)
        mounted.close()
    assert not is_mounted(str(mountpoint))
