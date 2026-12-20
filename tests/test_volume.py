import errno

import pytest

from ramusb.devices.memory import MemoryDevice
from ramusb.errors import FSError
from ramusb.volume import RENAME_NOREPLACE, Volume

BLOCK = 64 * 1024


@pytest.fixture
def volume():
    vol = Volume(MemoryDevice(2 * 1024 * 1024), uid=1000, gid=1000)
    yield vol
    vol.close()


def assert_errno(code, function, *args, **kwargs):
    with pytest.raises(FSError) as error:
        function(*args, **kwargs)
    assert error.value.errno == code


def test_root(volume):
    root = volume.get(1)
    assert root.is_dir
    assert volume.lookup(1, ".").ino == 1
    assert volume.lookup(1, "..").ino == 1
    assert volume.list_dir(1) == []
    assert volume.statfs()["blocks"] == 32


def test_create_and_io(volume):
    node = volume.create(1, "file.txt")
    assert node.uid == 1000 and node.gid == 1000
    volume.write(node.ino, 0, b"hello")
    assert volume.read(node.ino, 0, 100) == b"hello"
    assert volume.get(node.ino).size == 5
    assert volume.read(node.ino, 2, 2) == b"ll"
    assert volume.read(node.ino, 100, 10) == b""
    assert volume.get(1).children["file.txt"] == node.ino


def test_create_duplicate(volume):
    volume.create(1, "a")
    assert_errno(errno.EEXIST, volume.create, 1, "a")


def test_invalid_names(volume):
    for name in ("", ".", "..", "a/b", "x" * 300):
        assert_errno(
            errno.EINVAL if name != "x" * 300 else errno.ENAMETOOLONG,
            volume.create,
            1,
            name,
        )


def test_mkdir_and_listing(volume):
    volume.mkdir(1, "b", mode=0o700)
    volume.mkdir(1, "a")
    volume.create(1, "c")
    assert [name for name, _ino, _kind in volume.list_dir(1)] == ["a", "b", "c"]
    assert volume.get(1).children["b"]
    assert volume.list_dir(volume.lookup(1, "a").ino) == []
    assert_errno(errno.ENOTDIR, volume.list_dir, volume.lookup(1, "c").ino)


def test_write_across_blocks(volume):
    node = volume.create(1, "big")
    data = bytes(range(256)) * (BLOCK // 256 + 300)  # ~139 KiB, three blocks
    volume.write(node.ino, 0, data)
    assert volume.read(node.ino, 0, len(data)) == data
    assert len(volume.get(node.ino).blocks) == 3

    # overwrite the middle of a block
    volume.write(node.ino, 1000, b"XYZ")
    got = volume.read(node.ino, 900, 200)
    assert got[100:103] == b"XYZ"


def test_sparse_write(volume):
    node = volume.create(1, "sparse")
    volume.write(node.ino, 100_000, b"Z")
    data = volume.read(node.ino, 0, 100_001)
    assert len(data) == 100_001
    assert data[:100_000] == b"\0" * 100_000
    assert data[100_000:] == b"Z"
    assert volume.get(node.ino).size == 100_001


def test_truncate_shrink_and_grow(volume):
    node = volume.create(1, "t")
    volume.write(node.ino, 0, b"abcdef")
    volume.truncate(node.ino, 3)
    assert volume.read(node.ino, 0, 100) == b"abc"
    volume.truncate(node.ino, 6)
    assert volume.read(node.ino, 0, 100) == b"abc\0\0\0"


def test_truncate_zero_frees_blocks(volume):
    node = volume.create(1, "t")
    volume.write(node.ino, 0, b"x" * (3 * BLOCK))
    used = len(volume.get(node.ino).blocks)
    assert used == 3
    volume.truncate(node.ino, 0)
    assert volume.get(node.ino).blocks == {}
    assert volume.free_blocks == volume.total_blocks


def test_truncate_beyond_capacity(volume):
    node = volume.create(1, "t")
    assert_errno(errno.ENOSPC, volume.truncate, node.ino, 3 * 1024 * 1024)


def test_enospc(volume):
    node = volume.create(1, "big")
    before = volume.free_blocks
    assert_errno(errno.ENOSPC, volume.write, node.ino, 0, b"x" * (3 * 1024 * 1024))
    assert volume.free_blocks == before


def test_unlink_frees_blocks(volume):
    node = volume.create(1, "f")
    volume.write(node.ino, 0, b"x" * (2 * BLOCK))
    volume.unlink(1, "f")
    assert volume.free_blocks == volume.total_blocks
    assert_errno(errno.ENOENT, volume.get, node.ino)


def test_rmdir(volume):
    volume.mkdir(1, "empty")
    volume.rmdir(1, "empty")
    assert volume.list_dir(1) == []
    volume.mkdir(1, "full")
    volume.create(volume.lookup(1, "full").ino, "x")
    assert_errno(errno.ENOTEMPTY, volume.rmdir, 1, "full")
    volume.create(1, "file")
    assert_errno(errno.ENOTDIR, volume.rmdir, 1, "file")


def test_rename_file(volume):
    node = volume.create(1, "old")
    volume.write(node.ino, 0, b"data")
    volume.mkdir(1, "dir")
    target = volume.lookup(1, "dir")
    volume.rename(1, "old", target.ino, "new")
    assert not volume.get(1).children.get("old")
    assert volume.lookup(target.ino, "new").ino == node.ino
    assert volume.read(node.ino, 0, 4) == b"data"


def test_rename_replace_file(volume):
    first = volume.create(1, "a")
    second = volume.create(1, "b")
    volume.write(first.ino, 0, b"first")
    volume.write(second.ino, 0, b"second")
    volume.rename(1, "a", 1, "b")
    assert volume.lookup(1, "b").ino == first.ino
    assert volume.read(first.ino, 0, 10) == b"first"
    assert_errno(errno.ENOENT, volume.get, second.ino)


def test_rename_noreplace(volume):
    volume.create(1, "a")
    volume.create(1, "b")
    assert_errno(errno.EEXIST, volume.rename, 1, "a", 1, "b", RENAME_NOREPLACE)


def test_rename_dir_into_itself(volume):
    parent = volume.mkdir(1, "parent")
    child = volume.mkdir(parent.ino, "child")
    assert_errno(errno.EINVAL, volume.rename, 1, "parent", child.ino, "moved")


def test_rename_type_mismatch(volume):
    volume.create(1, "file")
    volume.mkdir(1, "dir")
    assert_errno(errno.EISDIR, volume.rename, 1, "file", 1, "dir")
    assert_errno(errno.ENOTDIR, volume.rename, 1, "dir", 1, "file")


def test_rename_same_name(volume):
    volume.create(1, "a")
    volume.rename(1, "a", 1, "a")
    assert volume.list_dir(1)


def test_setattr(volume):
    node = volume.create(1, "f")
    volume.setattr(node.ino, mode=0o600, uid=2000, gid=3000)
    updated = volume.get(node.ino)
    assert updated.mode == 0o600
    assert updated.uid == 2000 and updated.gid == 3000
    volume.setattr(node.ino, size=10)
    assert volume.get(node.ino).size == 10
    volume.setattr(node.ino, atime=123.5, mtime=456.25)
    assert volume.get(node.ino).atime == 123.5
    assert volume.get(node.ino).mtime == 456.25


def test_statfs(volume):
    info = volume.statfs()
    assert info["block_size"] == BLOCK
    assert info["blocks"] == 32
    assert info["free"] == 32
    node = volume.create(1, "f")
    volume.write(node.ino, 0, b"x")
    info = volume.statfs()
    assert info["free"] == 31
    assert info["files"] == 2


def test_nlink(volume):
    assert volume.nlink(volume.get(1)) == 2
    volume.mkdir(1, "a")
    volume.mkdir(1, "b")
    assert volume.nlink(volume.get(1)) == 4
    volume.create(1, "file")
    assert volume.nlink(volume.get(1)) == 4


def test_directory_errors(volume):
    node = volume.create(1, "f")
    directory = volume.mkdir(1, "d")
    assert_errno(errno.EISDIR, volume.read, directory.ino, 0, 1)
    assert_errno(errno.EISDIR, volume.write, directory.ino, 0, b"x")
    assert_errno(errno.EISDIR, volume.truncate, directory.ino, 0)
    assert_errno(errno.EISDIR, volume.unlink, 1, "d")
    assert_errno(errno.ENOENT, volume.lookup, 1, "missing")
    assert_errno(errno.ENOTDIR, volume.lookup, node.ino, "x")
