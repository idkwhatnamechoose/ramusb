"""In-memory filesystem semantics backed by a sparse block device.

The same :class:`Volume` is used for RAM and VRAM volumes.  Metadata (inodes,
directory entries) lives in ordinary RAM while file contents are stored on the
block device.  Only blocks that a file actually uses are allocated, so a 8 GiB
VRAM volume with a 10 MiB file really occupies 10 MiB of GPU memory.
"""

from __future__ import annotations

import errno
import stat
import threading
import time
from array import array
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .devices.base import BLOCK_SIZE, StorageDevice
from .errors import BackendError, FSError, StorageError

NAME_MAX = 255
FILES_LIMIT = 1_000_000

RENAME_NOREPLACE = 1
RENAME_EXCHANGE = 2


@dataclass
class Node:
    ino: int
    kind: str  # "file" or "dir"
    mode: int  # permission bits only
    uid: int
    gid: int
    parent: int = 1
    size: int = 0
    atime: float = field(default_factory=time.time)
    mtime: float = field(default_factory=time.time)
    ctime: float = field(default_factory=time.time)
    blocks: Dict[int, int] = field(default_factory=dict)
    children: Dict[str, int] = field(default_factory=dict)

    @property
    def is_dir(self) -> bool:
        return self.kind == "dir"

    @property
    def st_mode(self) -> int:
        return (stat.S_IFDIR | self.mode) if self.is_dir else (stat.S_IFREG | self.mode)


class Volume:
    """A small POSIX-like filesystem on top of a :class:`StorageDevice`."""

    def __init__(
        self,
        device: StorageDevice,
        *,
        block_size: Optional[int] = None,
        uid: Optional[int] = None,
        gid: Optional[int] = None,
        clock=time.time,
    ) -> None:
        self.device = device
        self.block_size = int(block_size or device.block_size or BLOCK_SIZE)
        self.capacity = device.size - (device.size % self.block_size)
        self.total_blocks = self.capacity // self.block_size
        if self.total_blocks <= 0:
            raise BackendError("объём устройства меньше одного блока")
        self.uid = 0 if uid is None else int(uid)
        self.gid = 0 if gid is None else int(gid)
        self._clock = clock
        self._lock = threading.RLock()
        self._nodes: Dict[int, Node] = {}
        self._next_ino = 1
        self._free_blocks = array("L", range(self.total_blocks))
        # Use the highest block first; keeps low offsets (and the first VRAM
        # segment) free for the first files, which is slightly friendlier to
        # lazy allocation.
        self._free_blocks.reverse()
        now = self._clock()
        root = Node(
            ino=self._new_ino(),
            kind="dir",
            mode=0o755,
            uid=self.uid,
            gid=self.gid,
            parent=1,
            atime=now,
            mtime=now,
            ctime=now,
        )
        self._nodes[root.ino] = root

    # ------------------------------------------------------------------ utils
    @property
    def root(self) -> Node:
        return self._nodes[1]

    @property
    def free_blocks(self) -> int:
        return len(self._free_blocks)

    def _new_ino(self) -> int:
        ino = self._next_ino
        self._next_ino += 1
        return ino

    def _node(self, ino: int) -> Node:
        try:
            return self._nodes[int(ino)]
        except KeyError:
            raise FSError(errno.ENOENT, "inode %r not found" % (ino,))

    @staticmethod
    def _validate_name(name: str) -> None:
        if not name or name in (".", ".."):
            raise FSError(errno.EINVAL, "invalid name %r" % (name,))
        if "/" in name or "\0" in name:
            raise FSError(errno.EINVAL, "invalid name %r" % (name,))
        if len(name.encode("utf-8", "surrogateescape")) > NAME_MAX:
            raise FSError(errno.ENAMETOOLONG)

    def _child(self, parent: Node, name: str) -> Node:
        if not parent.is_dir:
            raise FSError(errno.ENOTDIR)
        ino = parent.children.get(name)
        if ino is None:
            raise FSError(errno.ENOENT)
        return self._nodes[ino]

    def _lookup_locked(self, parent: Node, name: str) -> Node:
        self._validate_name(name)
        return self._child(parent, name)

    def _free_node_blocks(self, node: Node) -> None:
        for phys in node.blocks.values():
            self._free_blocks.append(phys)
        node.blocks.clear()

    def _alloc_block(self) -> int:
        if not self._free_blocks:
            raise FSError(errno.ENOSPC)
        return int(self._free_blocks.pop())

    def _touch(self, node: Node, *, mtime: bool = True) -> None:
        now = self._clock()
        if mtime:
            node.mtime = now
        node.ctime = now

    def _is_ancestor(self, ancestor: Node, node: Node) -> bool:
        current = node
        seen = set()
        while current.ino not in seen:
            if current.ino == ancestor.ino:
                return True
            seen.add(current.ino)
            if current.ino == 1:
                return False
            current = self._nodes[current.parent]
        return False

    # ------------------------------------------------------------------ lookup
    def get(self, ino: int) -> Node:
        with self._lock:
            return self._node(ino)

    def lookup(self, parent_ino: int, name: str) -> Node:
        with self._lock:
            parent = self._node(parent_ino)
            if name == ".":
                return parent
            if name == "..":
                return self._node(parent.parent)
            return self._lookup_locked(parent, name)

    # ---------------------------------------------------------------- creation
    def create(
        self,
        parent_ino: int,
        name: str,
        mode: int = 0o644,
        uid: Optional[int] = None,
        gid: Optional[int] = None,
    ) -> Node:
        with self._lock:
            parent = self._node(parent_ino)
            if not parent.is_dir:
                raise FSError(errno.ENOTDIR)
            self._validate_name(name)
            if name in parent.children:
                raise FSError(errno.EEXIST)
            if len(self._nodes) >= FILES_LIMIT:
                raise FSError(errno.ENOSPC)
            now = self._clock()
            node = Node(
                ino=self._new_ino(),
                kind="file",
                mode=mode & 0o7777,
                uid=self.uid if uid is None else uid,
                gid=self.gid if gid is None else gid,
                parent=parent.ino,
                atime=now,
                mtime=now,
                ctime=now,
            )
            self._nodes[node.ino] = node
            parent.children[name] = node.ino
            self._touch(parent)
            return node

    def mkdir(
        self,
        parent_ino: int,
        name: str,
        mode: int = 0o755,
        uid: Optional[int] = None,
        gid: Optional[int] = None,
    ) -> Node:
        with self._lock:
            parent = self._node(parent_ino)
            if not parent.is_dir:
                raise FSError(errno.ENOTDIR)
            self._validate_name(name)
            if name in parent.children:
                raise FSError(errno.EEXIST)
            if len(self._nodes) >= FILES_LIMIT:
                raise FSError(errno.ENOSPC)
            now = self._clock()
            node = Node(
                ino=self._new_ino(),
                kind="dir",
                mode=mode & 0o7777,
                uid=self.uid if uid is None else uid,
                gid=self.gid if gid is None else gid,
                parent=parent.ino,
                atime=now,
                mtime=now,
                ctime=now,
            )
            self._nodes[node.ino] = node
            parent.children[name] = node.ino
            self._touch(parent)
            return node

    # -------------------------------------------------------------------- I/O
    def read(self, ino: int, offset: int, size: int) -> bytes:
        with self._lock:
            node = self._node(ino)
            if node.is_dir:
                raise FSError(errno.EISDIR)
            if offset < 0 or size < 0:
                raise FSError(errno.EINVAL)
            if offset >= node.size or size == 0:
                return b""
            end = min(node.size, offset + size)
            bs = self.block_size
            chunks: List[bytes] = []
            position = offset
            while position < end:
                logical = position // bs
                within = position % bs
                take = min(end - position, bs - within)
                phys = node.blocks.get(logical)
                if phys is None:
                    chunks.append(b"\0" * take)
                else:
                    block = self.device.read(phys * bs, bs)
                    chunks.append(block[within : within + take])
                position += take
            node.atime = self._clock()
            return b"".join(chunks)

    def write(self, ino: int, offset: int, data: bytes) -> int:
        with self._lock:
            node = self._node(ino)
            if node.is_dir:
                raise FSError(errno.EISDIR)
            if offset < 0:
                raise FSError(errno.EINVAL)
            data = bytes(data)
            if not data:
                return 0
            end = offset + len(data)
            if end > self.capacity:
                raise FSError(errno.ENOSPC)

            bs = self.block_size
            first = offset // bs
            last = (end - 1) // bs
            missing = 0
            for logical in range(first, last + 1):
                if logical not in node.blocks:
                    missing += 1
            if missing > len(self._free_blocks):
                raise FSError(errno.ENOSPC)

            position = offset
            index = 0
            while index < len(data):
                logical = position // bs
                within = position % bs
                take = min(bs - within, len(data) - index)
                phys = node.blocks.get(logical)
                if phys is None:
                    block = bytearray(bs)
                    phys = self._alloc_block()
                    node.blocks[logical] = phys
                elif within == 0 and take == bs:
                    block = None  # full overwrite: skip the read
                else:
                    block = bytearray(self.device.read(phys * bs, bs))
                if block is None:
                    self.device.write(phys * bs, data[index : index + take])
                else:
                    block[within : within + take] = data[index : index + take]
                    self.device.write(phys * bs, bytes(block))
                position += take
                index += take

            if end > node.size:
                node.size = end
            self._touch(node)
            return len(data)

    def truncate(self, ino: int, size: int) -> None:
        with self._lock:
            node = self._node(ino)
            if node.is_dir:
                raise FSError(errno.EISDIR)
            if size < 0:
                raise FSError(errno.EINVAL)
            if size > self.capacity:
                raise FSError(errno.ENOSPC)
            if size == node.size:
                return
            bs = self.block_size
            if size < node.size:
                keep_blocks = (size + bs - 1) // bs
                for logical in [b for b in node.blocks if b >= keep_blocks]:
                    self._free_blocks.append(node.blocks.pop(logical))
                remainder = size % bs
                if remainder:
                    logical = size // bs
                    phys = node.blocks.get(logical)
                    if phys is not None:
                        block = bytearray(self.device.read(phys * bs, bs))
                        block[remainder:] = b"\0" * (bs - remainder)
                        self.device.write(phys * bs, bytes(block))
            node.size = size
            self._touch(node)

    # -------------------------------------------------------------- namespace
    def unlink(self, parent_ino: int, name: str) -> None:
        with self._lock:
            parent = self._node(parent_ino)
            node = self._lookup_locked(parent, name)
            if node.is_dir:
                raise FSError(errno.EISDIR)
            self._free_node_blocks(node)
            del parent.children[name]
            del self._nodes[node.ino]
            self._touch(parent)

    def rmdir(self, parent_ino: int, name: str) -> None:
        with self._lock:
            parent = self._node(parent_ino)
            node = self._lookup_locked(parent, name)
            if not node.is_dir:
                raise FSError(errno.ENOTDIR)
            if node.children:
                raise FSError(errno.ENOTEMPTY)
            del parent.children[name]
            del self._nodes[node.ino]
            self._touch(parent)

    def rename(
        self,
        parent_ino: int,
        name: str,
        new_parent_ino: int,
        new_name: str,
        flags: int = 0,
    ) -> None:
        with self._lock:
            parent = self._node(parent_ino)
            new_parent = self._node(new_parent_ino)
            source = self._lookup_locked(parent, name)
            self._validate_name(new_name)
            if flags & ~(RENAME_NOREPLACE):
                raise FSError(errno.EINVAL)
            if not new_parent.is_dir:
                raise FSError(errno.ENOTDIR)
            if source.is_dir and self._is_ancestor(source, new_parent):
                raise FSError(errno.EINVAL)

            target_ino = new_parent.children.get(new_name)
            if target_ino == source.ino:
                return
            target = self._nodes.get(target_ino) if target_ino is not None else None
            if target is not None:
                if flags & RENAME_NOREPLACE:
                    raise FSError(errno.EEXIST)
                if source.is_dir and not target.is_dir:
                    raise FSError(errno.ENOTDIR)
                if not source.is_dir and target.is_dir:
                    raise FSError(errno.EISDIR)
                if target.is_dir and target.children:
                    raise FSError(errno.ENOTEMPTY)
                if target.is_dir:
                    del self._nodes[target.ino]
                else:
                    self._free_node_blocks(target)
                    del self._nodes[target.ino]

            del parent.children[name]
            new_parent.children[new_name] = source.ino
            source.parent = new_parent.ino
            self._touch(source)
            self._touch(parent)
            self._touch(new_parent)

    # ------------------------------------------------------------- attributes
    def setattr(
        self,
        ino: int,
        *,
        size: Optional[int] = None,
        mode: Optional[int] = None,
        uid: Optional[int] = None,
        gid: Optional[int] = None,
        atime: Optional[float] = None,
        mtime: Optional[float] = None,
        ctime: Optional[float] = None,
    ) -> None:
        with self._lock:
            node = self._node(ino)
            if size is not None:
                self.truncate(ino, size)
                node = self._node(ino)
            if mode is not None:
                node.mode = mode & 0o7777
            if uid is not None:
                node.uid = uid
            if gid is not None:
                node.gid = gid
            if atime is not None:
                node.atime = atime
            if mtime is not None:
                node.mtime = mtime
            if ctime is not None:
                node.ctime = ctime
            else:
                node.ctime = self._clock()
            if size is None and mode is None and uid is None and gid is None:
                if atime is None and mtime is None:
                    node.ctime = self._clock()

    def list_dir(self, ino: int) -> List[Tuple[str, int, str]]:
        with self._lock:
            node = self._node(ino)
            if not node.is_dir:
                raise FSError(errno.ENOTDIR)
            entries = sorted(node.children.items(), key=lambda item: item[0])
            return [
                (name, child_ino, self._nodes[child_ino].kind)
                for name, child_ino in entries
            ]

    def nlink(self, node: Node) -> int:
        if not node.is_dir:
            return 1
        subdirs = sum(
            1 for child_ino in node.children.values() if self._nodes[child_ino].is_dir
        )
        return 2 + subdirs

    def used_blocks(self, node: Node) -> int:
        return len(node.blocks)

    def statfs(self) -> Dict[str, int]:
        with self._lock:
            return {
                "block_size": self.block_size,
                "blocks": self.total_blocks,
                "free": len(self._free_blocks),
                "avail": len(self._free_blocks),
                "files": len(self._nodes),
                "ffree": max(0, FILES_LIMIT - len(self._nodes)),
                "namelen": NAME_MAX,
            }

    def close(self) -> None:
        with self._lock:
            self.device.close()


def make_ram_volume(size: int, **kwargs) -> Volume:
    """Convenience helper: create a RAM volume of ``size`` bytes."""
    from .devices.memory import MemoryDevice

    return Volume(MemoryDevice(size), **kwargs)


__all__ = ["Node", "Volume", "make_ram_volume", "StorageError"]
