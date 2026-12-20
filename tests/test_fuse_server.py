import pytest

from ramusb.devices.memory import MemoryDevice
from ramusb.errors import BackendError
from ramusb.fuse.server import FuseServer, fuse_available
from ramusb.volume import Volume


def test_fuse_available_shape():
    available, info = fuse_available()
    assert isinstance(available, bool)
    assert isinstance(info, str)


def test_nonempty_mountpoint_refused(tmp_path):
    (tmp_path / "keep.txt").write_text("data")
    volume = Volume(MemoryDevice(1024 * 1024))
    server = FuseServer(volume, str(tmp_path))
    with pytest.raises(BackendError):
        server.start()
    volume.close()


def test_mountpoint_is_file(tmp_path):
    target = tmp_path / "file"
    target.write_text("x")
    volume = Volume(MemoryDevice(1024 * 1024))
    server = FuseServer(volume, str(target))
    with pytest.raises(BackendError):
        server.start()
    volume.close()
