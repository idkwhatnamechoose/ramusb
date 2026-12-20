import struct

from ramusb.devices.memory import MemoryDevice
from ramusb.fuse import protocol as proto
from ramusb.volume import Volume


def test_struct_sizes():
    assert proto.IN_HEADER.size == 40
    assert proto.OUT_HEADER.size == 16
    assert proto.ATTR.size == 88
    assert proto.ENTRY_OUT.size + proto.ATTR.size == 128
    assert proto.ATTR_OUT.size + proto.ATTR.size == 104
    assert proto.INIT_OUT.size == 64
    assert proto.STATFS_OUT.size == 80
    assert proto.SETATTR_IN.size == 88


def test_split_time():
    assert proto.split_time(12.5) == (12, 500_000_000)
    assert proto.split_time(0.5) == (0, 500_000_000)
    assert proto.split_time(-0.5) == (0, 0)
    assert proto.split_time(1.9999999999)[1] <= 999_999_999


def test_pack_attr():
    volume = Volume(MemoryDevice(1024 * 1024), uid=1000, gid=1000)
    node = volume.create(1, "f", mode=0o640)
    volume.write(node.ino, 0, b"hello")
    node = volume.get(node.ino)
    node.atime = 10.25
    node.mtime = 20.5
    node.ctime = 30.75
    raw = proto.pack_attr(node, volume)
    values = proto.ATTR.unpack(raw)
    (
        ino,
        size,
        blocks,
        atime,
        mtime,
        ctime,
        atime_ns,
        mtime_ns,
        ctime_ns,
        mode,
        nlink,
        uid,
        gid,
        rdev,
        blksize,
        flags,
    ) = values
    assert ino == node.ino
    assert size == 5
    assert blocks == volume.block_size // 512
    assert atime == 10 and atime_ns == 250_000_000
    assert mtime == 20 and mtime_ns == 500_000_000
    assert ctime == 30 and ctime_ns == 750_000_000
    assert mode & 0o7777 == 0o640
    assert nlink == 1
    assert uid == 1000
    assert blksize == volume.block_size
    volume.close()


def test_pack_entry_and_attr_out():
    volume = Volume(MemoryDevice(1024 * 1024), uid=0, gid=0)
    node = volume.mkdir(1, "d")
    entry = proto.pack_entry(node, volume)
    nodeid, generation, entry_valid, attr_valid, entry_ns, attr_ns = (
        proto.ENTRY_OUT.unpack_from(entry)
    )
    assert nodeid == node.ino
    assert generation == 0
    assert entry_valid >= 0
    assert proto.ATTR.size == len(entry) - proto.ENTRY_OUT.size

    attrs = proto.pack_attr_out(node, volume)
    assert len(attrs) == proto.ATTR_OUT.size + proto.ATTR.size
    volume.close()


def test_pack_dirent_alignment():
    for name in ("a", "abc", "abcdefgh", "abcdefghij"):
        raw = proto.pack_dirent(42, 7, name, "file")
        assert len(raw) % 8 == 0
        ino, cookie, namelen, dtype = proto.DIRENT.unpack_from(raw)
        assert ino == 42
        assert cookie == 7
        assert namelen == len(name.encode())
        assert dtype == proto.DT_REG
        assert raw[proto.DIRENT.size : proto.DIRENT.size + namelen] == name.encode()
    raw = proto.pack_dirent(1, 1, "dir", "dir")
    assert proto.DIRENT.unpack_from(raw)[3] == proto.DT_DIR


def test_pack_init_out():
    raw = proto.pack_init_out(36, 128 * 1024)
    assert len(raw) == 64
    (
        major,
        minor,
        max_readahead,
        flags,
        max_background,
        congestion,
        max_write,
        time_gran,
    ) = struct.unpack_from("<4IHH2I", raw)
    assert major == 7
    assert minor == 31
    assert max_readahead == 128 * 1024
    assert flags & proto.FUSE_BIG_WRITES
    assert max_write == proto.MAX_WRITE


def test_pack_statfs():
    values = {
        "block_size": 65536,
        "blocks": 100,
        "free": 50,
        "avail": 50,
        "files": 10,
        "ffree": 90,
        "namelen": 255,
    }
    raw = proto.pack_statfs(values)
    assert len(raw) == 80
    blocks, bfree, bavail, files, ffree, bsize, namelen = struct.unpack_from(
        "<5Q4I", raw
    )[:7]
    assert (blocks, bfree, bavail, files, ffree, bsize, namelen) == (
        100,
        50,
        50,
        10,
        90,
        65536,
        255,
    )
