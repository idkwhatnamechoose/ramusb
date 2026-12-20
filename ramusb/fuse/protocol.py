"""Structures and constants of the Linux FUSE kernel protocol (ABI 7.x).

Only the subset needed by ramusb is declared.  Layouts follow
``include/uapi/linux/fuse.h``; sizes are asserted at import time so a typo can
never silently corrupt a reply.
"""

from __future__ import annotations

import stat
import struct
from typing import Tuple

FUSE_KERNEL_VERSION = 7
#: We speak ABI 7.31; newer kernels happily negotiate a lower minor version.
FUSE_KERNEL_MINOR_VERSION = 31

#: Let the kernel send writes larger than one page (up to MAX_WRITE).
FUSE_BIG_WRITES = 1 << 5
FUSE_ROOT_ID = 1

# --- opcodes ---------------------------------------------------------------
FUSE_LOOKUP = 1
FUSE_FORGET = 2
FUSE_GETATTR = 3
FUSE_SETATTR = 4
FUSE_READLINK = 5
FUSE_SYMLINK = 6
FUSE_MKNOD = 8
FUSE_MKDIR = 9
FUSE_UNLINK = 10
FUSE_RMDIR = 11
FUSE_RENAME = 12
FUSE_LINK = 13
FUSE_OPEN = 14
FUSE_READ = 15
FUSE_WRITE = 16
FUSE_STATFS = 17
FUSE_RELEASE = 18
FUSE_FSYNC = 20
FUSE_SETXATTR = 21
FUSE_GETXATTR = 22
FUSE_LISTXATTR = 23
FUSE_REMOVEXATTR = 24
FUSE_FLUSH = 25
FUSE_INIT = 26
FUSE_OPENDIR = 27
FUSE_READDIR = 28
FUSE_RELEASEDIR = 29
FUSE_FSYNCDIR = 30
FUSE_GETLK = 31
FUSE_SETLK = 32
FUSE_SETLKW = 33
FUSE_ACCESS = 34
FUSE_CREATE = 35
FUSE_INTERRUPT = 36
FUSE_BMAP = 37
FUSE_DESTROY = 38
FUSE_IOCTL = 39
FUSE_POLL = 40
FUSE_NOTIFY_REPLY = 41
FUSE_BATCH_FORGET = 42
FUSE_FALLOCATE = 43
FUSE_READDIRPLUS = 44
FUSE_RENAME2 = 45
FUSE_LSEEK = 46
FUSE_COPY_FILE_RANGE = 47

# --- structs ---------------------------------------------------------------
IN_HEADER = struct.Struct("<IIQQIIII")  # fuse_in_header, 40 bytes
OUT_HEADER = struct.Struct("<IiQ")  # fuse_out_header, 16 bytes
ATTR = struct.Struct("<6Q10I")  # fuse_attr, 88 bytes
ENTRY_OUT = struct.Struct("<QQQQII")  # fuse_entry_out, 40 bytes + attr
ATTR_OUT = struct.Struct("<QII")  # fuse_attr_out, 16 bytes + attr
OPEN_OUT = struct.Struct("<QII")  # fuse_open_out, 16 bytes
WRITE_OUT = struct.Struct("<II")  # fuse_write_out, 8 bytes
STATFS_OUT = struct.Struct("<5Q4I6I")  # fuse_statfs_out, 80 bytes
INIT_OUT = struct.Struct("<4IHH2I2H2I6I")  # fuse_init_out, 64 bytes
WRITE_IN = struct.Struct("<QQIIQII")  # fuse_write_in, 40 bytes
READ_IN = struct.Struct("<QQIIQII")  # fuse_read_in, 40 bytes
GETATTR_IN = struct.Struct("<IIQ")  # fuse_getattr_in, 16 bytes
SETATTR_IN = struct.Struct("<II6Q8I")  # fuse_setattr_in, 88 bytes
MKNOD_IN = struct.Struct("<IIII")  # fuse_mknod_in, 16 bytes
MKDIR_IN = struct.Struct("<II")  # fuse_mkdir_in, 8 bytes
CREATE_IN = struct.Struct("<IIII")  # fuse_create_in, 16 bytes
RENAME_IN = struct.Struct("<Q")  # fuse_rename_in, 8 bytes
RENAME2_IN = struct.Struct("<QII")  # fuse_rename2_in, 16 bytes
RELEASE_IN = struct.Struct("<QIIQ")  # fuse_release_in, 24 bytes
FLUSH_IN = struct.Struct("<QIIQ")  # fuse_flush_in, 24 bytes
FSYNC_IN = struct.Struct("<QII")  # fuse_fsync_in, 16 bytes
ACCESS_IN = struct.Struct("<II")  # fuse_access_in, 8 bytes
FORGET_IN = struct.Struct("<Q")  # fuse_forget_in, 8 bytes
BATCH_FORGET_IN = struct.Struct("<II")  # fuse_batch_forget_in header
DIRENT = struct.Struct("<QQII")  # fuse_dirent, 24 bytes + name

assert IN_HEADER.size == 40
assert OUT_HEADER.size == 16
assert ATTR.size == 88
assert ATTR_OUT.size + ATTR.size == 104
assert ENTRY_OUT.size + ATTR.size == 128
assert INIT_OUT.size == 64
assert STATFS_OUT.size == 80
assert MKNOD_IN.size == 16
assert RENAME2_IN.size == 16
assert SETATTR_IN.size == 88

# --- misc constants --------------------------------------------------------
FATTR_MODE = 1 << 0
FATTR_UID = 1 << 1
FATTR_GID = 1 << 2
FATTR_SIZE = 1 << 3
FATTR_ATIME = 1 << 4
FATTR_MTIME = 1 << 5
FATTR_FH = 1 << 6
FATTR_ATIME_NOW = 1 << 7
FATTR_MTIME_NOW = 1 << 8
FATTR_LOCKOWNER = 1 << 9
FATTR_CTIME = 1 << 10

RENAME_NOREPLACE = 1
RENAME_EXCHANGE = 2

DT_DIR = 4
DT_REG = 8
DT_LNK = 10

MAX_WRITE = 128 * 1024
ATTR_TIMEOUT = 1.0


def split_time(value: float) -> Tuple[int, int]:
    seconds = int(value)
    nanos = int((value - seconds) * 1_000_000_000)
    if nanos < 0:
        nanos = 0
    if nanos > 999_999_999:
        nanos = 999_999_999
    return seconds, nanos


def pack_attr(node, volume) -> bytes:
    asec, ansec = split_time(node.atime)
    msec, mnsec = split_time(node.mtime)
    csec, cnsec = split_time(node.ctime)
    blocks = volume.used_blocks(node) * max(1, volume.block_size // 512)
    return ATTR.pack(
        node.ino,
        node.size,
        blocks,
        asec,
        msec,
        csec,
        ansec,
        mnsec,
        cnsec,
        node.st_mode,
        volume.nlink(node),
        node.uid,
        node.gid,
        0,  # rdev
        volume.block_size,
        0,  # flags
    )


def pack_entry(node, volume) -> bytes:
    sec, nsec = split_time(ATTR_TIMEOUT)
    return ENTRY_OUT.pack(node.ino, 0, sec, sec, nsec, nsec) + pack_attr(node, volume)


def pack_attr_out(node, volume) -> bytes:
    sec, nsec = split_time(ATTR_TIMEOUT)
    return ATTR_OUT.pack(sec, nsec, 0) + pack_attr(node, volume)


def pack_open(fh: int, flags: int = 0) -> bytes:
    return OPEN_OUT.pack(fh, flags, 0)


def pack_write_out(size: int) -> bytes:
    return WRITE_OUT.pack(size, 0)


def pack_statfs(values) -> bytes:
    return STATFS_OUT.pack(
        values["blocks"],
        values["free"],
        values["avail"],
        values["files"],
        values["ffree"],
        values["block_size"],
        values["namelen"],
        values["block_size"],  # frsize
        0,
        0,
        0,
        0,
        0,
        0,
        0,
    )


def pack_init_out(kernel_minor: int, max_readahead: int) -> bytes:
    return INIT_OUT.pack(
        FUSE_KERNEL_VERSION,
        min(kernel_minor, FUSE_KERNEL_MINOR_VERSION),
        max_readahead,
        FUSE_BIG_WRITES,
        0,  # max_background
        0,  # congestion_threshold
        MAX_WRITE,
        1,  # time_gran
        0,  # max_pages
        0,  # map_alignment
        0,  # flags2
        0,  # max_stack_depth
        0,
        0,
        0,
        0,
        0,
        0,
    )


def dtype_for_kind(kind: str) -> int:
    return DT_DIR if kind == "dir" else DT_REG


def pack_dirent(ino: int, cookie: int, name: str, kind: str) -> bytes:
    encoded = name.encode("utf-8", "surrogateescape")
    padding = (8 - (len(encoded) % 8)) % 8
    return (
        DIRENT.pack(ino, cookie, len(encoded), dtype_for_kind(kind))
        + encoded
        + b"\0" * padding
    )


def mode_type(mode: int) -> int:
    return stat.S_IFMT(mode)
