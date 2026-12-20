"""WinFsp operations backed by :class:`ramusb.volume.Volume`.

This module is imported only on Windows (and only when WinFsp is available).
The adapter keeps WinFsp's file handles as inode numbers and implements the
Windows-visible namespace (case-insensitive lookup, drive-letter volume).
"""

from __future__ import annotations

import errno
import logging
import threading
import time
from functools import wraps
from typing import Optional, Tuple

from winfspy import (
    CREATE_FILE_CREATE_OPTIONS,
    FILE_ATTRIBUTE,
    BaseFileSystemOperations,
    FileSystem,
    NTStatusError,
)
from winfspy.plumbing import (
    NTSTATUS,
    SecurityDescriptor,
    filetime_now,
    posix_to_ntstatus,
)

from ..errors import FSError, StorageError
from ..volume import NAME_MAX, Node, Volume
from .paths import filetime_to_unix, split_path, unix_to_filetime

LOG = logging.getLogger("ramusb.winfsp")

_DIRECTORY = int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_DIRECTORY)
_ARCHIVE = int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_ARCHIVE)
_READONLY = int(FILE_ATTRIBUTE.FILE_ATTRIBUTE_READONLY)
_INVALID_ATTRIBUTES = int(FILE_ATTRIBUTE.INVALID_FILE_ATTRIBUTES)

_CLEANUP_DELETE = 0x01
_CLEANUP_SET_ACCESS = 0x20
_CLEANUP_SET_WRITE = 0x40
_CLEANUP_SET_CHANGE = 0x80

_DEFAULT_SECURITY = "O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;WD)"


class _StatusError(NTStatusError):
    """An :class:`NTStatusError` carrying an explicit NTSTATUS value."""

    def __init__(self, status) -> None:
        self._status = status

    @property
    def value(self):  # noqa: D401 - matches winfspy's interface
        return self._status


def _status_for(exc: Exception):
    code = getattr(exc, "errno", errno.EIO)
    try:
        return posix_to_ntstatus(int(code))
    except KeyError:
        return NTSTATUS.STATUS_UNEXPECTED_IO_ERROR


def _guard(function):
    @wraps(function)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            try:
                return function(self, *args, **kwargs)
            except (FSError, StorageError) as exc:
                raise _StatusError(_status_for(exc)) from None

    return wrapper


class WinFileContext:
    """Handle context passed back by WinFsp for every open file."""

    __slots__ = ("ino",)

    def __init__(self, ino: int) -> None:
        self.ino = int(ino)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "WinFileContext(%d)" % self.ino


class RamusbOperations(BaseFileSystemOperations):
    def __init__(self, volume: Volume, label: str = "ramusb") -> None:
        super().__init__()
        self.volume = volume
        self.label = (label or "ramusb")[:31]
        self._lock = threading.RLock()
        self._security = SecurityDescriptor.from_string(_DEFAULT_SECURITY)

    # ------------------------------------------------------------- namespace
    def _find_child(
        self, parent: Node, name: str
    ) -> Tuple[Optional[str], Optional[Node]]:
        folded = name.casefold()
        for existing, ino in parent.children.items():
            if existing.casefold() == folded:
                return existing, self.volume.get(ino)
        return None, None

    def _resolve(self, path: str) -> Node:
        node = self.volume.root
        for component in split_path(path):
            if not node.is_dir:
                raise FSError(errno.ENOTDIR)
            _, child = self._find_child(node, component)
            if child is None:
                raise FSError(errno.ENOENT)
            node = child
        return node

    def _parent_and_name(self, path: str) -> Tuple[Node, str]:
        parts = split_path(path)
        if not parts:
            raise FSError(errno.EACCES)
        node = self.volume.root
        for component in parts[:-1]:
            if not node.is_dir:
                raise FSError(errno.ENOTDIR)
            _, child = self._find_child(node, component)
            if child is None:
                raise FSError(errno.ENOENT)
            node = child
        if not node.is_dir:
            raise FSError(errno.ENOTDIR)
        return node, parts[-1]

    def _name_of(self, node: Node) -> Optional[str]:
        if node.ino == self.volume.root.ino:
            return None
        parent = self.volume.get(node.parent)
        for name, ino in parent.children.items():
            if ino == node.ino:
                return name
        return None

    def _attributes(self, node: Node) -> int:
        attributes = _DIRECTORY if node.is_dir else _ARCHIVE
        if not (node.mode & 0o222):
            attributes |= _READONLY
        return attributes

    def _mode(self, attributes: int, is_dir: bool) -> int:
        mode = 0o755 if is_dir else 0o644
        if attributes != _INVALID_ATTRIBUTES and attributes & _READONLY:
            mode &= ~0o222
        return mode

    def _file_info(self, node: Node) -> dict:
        block_size = self.volume.block_size
        return {
            "file_attributes": self._attributes(node),
            "allocation_size": self.volume.used_blocks(node) * block_size,
            "file_size": node.size,
            "creation_time": unix_to_filetime(node.ctime),
            "last_access_time": unix_to_filetime(node.atime),
            "last_write_time": unix_to_filetime(node.mtime),
            "change_time": unix_to_filetime(node.ctime),
            "index_number": node.ino,
        }

    @_guard
    def get_volume_info(self):
        block_size = self.volume.block_size
        return {
            "total_size": self.volume.capacity,
            "free_size": self.volume.free_blocks * block_size,
            "volume_label": self.label,
        }

    @_guard
    def set_volume_label(self, volume_label):
        try:
            label = bytes(volume_label).decode("utf-16-le").rstrip("\x00")
        except (UnicodeDecodeError, TypeError):
            label = str(volume_label)
        self.label = label[:31]

    @_guard
    def get_security_by_name(self, file_name):
        node = self._resolve(file_name)
        return self._attributes(node), self._security.handle, self._security.size

    @_guard
    def get_security(self, file_context):
        return self._security

    @_guard
    def set_security(self, file_context, security_information, modification_descriptor):
        # A RAM disk has one shared descriptor; accepting changes keeps Windows
        # applications happy without storing a potentially unbounded ACL blob.
        return None

    @_guard
    def create(
        self,
        file_name,
        create_options,
        granted_access,
        file_attributes,
        security_descriptor,
        allocation_size,
    ):
        parent, name = self._parent_and_name(file_name)
        existing_name, _existing = self._find_child(parent, name)
        if existing_name is not None:
            raise FSError(errno.EEXIST)
        if len(name.encode("utf-16-le", "surrogatepass")) // 2 > NAME_MAX:
            raise FSError(errno.ENAMETOOLONG)
        is_dir = bool(create_options & CREATE_FILE_CREATE_OPTIONS.FILE_DIRECTORY_FILE)
        mode = self._mode(int(file_attributes), is_dir)
        if is_dir:
            node = self.volume.mkdir(parent.ino, name, mode=mode)
        else:
            node = self.volume.create(parent.ino, name, mode=mode)
        return WinFileContext(node.ino)

    @_guard
    def open(self, file_name, create_options, granted_access):
        return WinFileContext(self._resolve(file_name).ino)

    @_guard
    def overwrite(
        self,
        file_context,
        file_attributes,
        replace_file_attributes,
        allocation_size,
    ):
        node = self.volume.get(file_context.ino)
        self.volume.truncate(node.ino, 0)
        now = time.time()
        attributes = int(file_attributes)
        if attributes != _INVALID_ATTRIBUTES:
            if replace_file_attributes:
                mode = self._mode(attributes, node.is_dir)
            else:
                mode = node.mode
                if attributes & _READONLY:
                    mode &= ~0o222
            self.volume.setattr(node.ino, mode=mode, atime=now, mtime=now, ctime=now)
        else:
            self.volume.setattr(node.ino, atime=now, mtime=now, ctime=now)

    @_guard
    def cleanup(self, file_context, file_name, flags):
        try:
            node = self.volume.get(file_context.ino)
        except FSError:
            return
        if flags & _CLEANUP_DELETE:
            name = self._name_of(node)
            if name is not None:
                if node.is_dir:
                    if not node.children:
                        self.volume.rmdir(node.parent, name)
                else:
                    self.volume.unlink(node.parent, name)
            return
        atime = mtime = ctime = None
        if flags & _CLEANUP_SET_ACCESS:
            atime = time.time()
        if flags & _CLEANUP_SET_WRITE:
            mtime = time.time()
        if flags & _CLEANUP_SET_CHANGE:
            ctime = time.time()
        if atime is not None or mtime is not None or ctime is not None:
            self.volume.setattr(node.ino, atime=atime, mtime=mtime, ctime=ctime)

    @_guard
    def close(self, file_context):
        return None

    @_guard
    def read(self, file_context, offset, length):
        node = self.volume.get(file_context.ino)
        if node.is_dir:
            raise FSError(errno.EISDIR)
        if offset >= node.size or length <= 0:
            return b""
        return self.volume.read(node.ino, int(offset), int(length))

    @_guard
    def write(self, file_context, buffer, offset, write_to_end_of_file, constrained_io):
        node = self.volume.get(file_context.ino)
        if node.is_dir:
            raise FSError(errno.EISDIR)
        data = bytes(buffer)
        if write_to_end_of_file:
            offset = node.size
        offset = int(offset)
        if constrained_io:
            if offset >= node.size:
                return 0
            data = data[: node.size - offset]
        if not data:
            return 0
        return self.volume.write(node.ino, offset, data)

    @_guard
    def flush(self, file_context):
        return None

    @_guard
    def get_file_info(self, file_context):
        return self._file_info(self.volume.get(file_context.ino))

    @_guard
    def set_basic_info(
        self,
        file_context,
        file_attributes,
        creation_time,
        last_access_time,
        last_write_time,
        change_time,
        file_info,
    ):
        node = self.volume.get(file_context.ino)
        attributes = int(file_attributes)
        kwargs = {}
        if attributes != _INVALID_ATTRIBUTES:
            kwargs["mode"] = self._mode(attributes, node.is_dir)
        if creation_time:
            kwargs["ctime"] = filetime_to_unix(int(creation_time))
        if last_access_time:
            kwargs["atime"] = filetime_to_unix(int(last_access_time))
        if last_write_time:
            kwargs["mtime"] = filetime_to_unix(int(last_write_time))
        if change_time:
            kwargs["ctime"] = filetime_to_unix(int(change_time))
        if kwargs:
            self.volume.setattr(node.ino, **kwargs)
        return self._file_info(self.volume.get(node.ino))

    @_guard
    def set_file_size(self, file_context, new_size, set_allocation_size):
        node = self.volume.get(file_context.ino)
        if node.is_dir:
            raise FSError(errno.EISDIR)
        if not set_allocation_size:
            self.volume.truncate(node.ino, int(new_size))

    @_guard
    def can_delete(self, file_context, file_name):
        node = self.volume.get(file_context.ino)
        if node.is_dir and node.children:
            raise FSError(errno.ENOTEMPTY)

    @_guard
    def rename(self, file_context, file_name, new_file_name, replace_if_exists):
        node = self.volume.get(file_context.ino)
        old_name = self._name_of(node)
        if old_name is None:
            raise FSError(errno.EACCES)
        new_parent, new_name = self._parent_and_name(new_file_name)
        existing_name, existing = self._find_child(new_parent, new_name)
        if existing is not None and existing.ino != node.ino:
            if not replace_if_exists:
                raise FSError(errno.EEXIST)
        self.volume.rename(node.parent, old_name, new_parent.ino, new_name, flags=0)

    @_guard
    def read_directory(self, file_context, marker):
        node = self.volume.get(file_context.ino)
        if not node.is_dir:
            raise FSError(errno.ENOTDIR)
        entries = []
        if node.ino != self.volume.root.ino:
            parent = self.volume.get(node.parent)
            entries.append({"file_name": ".", **self._file_info(node)})
            entries.append({"file_name": "..", **self._file_info(parent)})
        for name, ino, _kind in self.volume.list_dir(node.ino):
            entries.append({"file_name": name, **self._file_info(self.volume.get(ino))})
        entries.sort(key=lambda item: item["file_name"].casefold())
        if not marker:
            return entries
        if isinstance(marker, (bytes, bytearray)):
            try:
                marker = bytes(marker).decode("utf-16-le")
            except UnicodeDecodeError:
                marker = bytes(marker).decode("utf-8", "replace")
        folded = str(marker).casefold()
        for index, entry in enumerate(entries):
            if entry["file_name"].casefold() == folded:
                return entries[index + 1 :]
        return []

    @_guard
    def get_dir_info_by_name(self, file_context, file_name):
        node = self.volume.get(file_context.ino)
        if not node.is_dir:
            raise FSError(errno.ENOTDIR)
        actual, child = self._find_child(node, file_name)
        if child is None or actual is None:
            raise FSError(errno.ENOENT)
        return {"file_name": actual, **self._file_info(child)}


def create_file_system(volume: Volume, mountpoint: str, label: str = "ramusb"):
    """Build (but do not start) a WinFsp file system for ``volume``."""
    from ..compat import is_drive_mount

    operations = RamusbOperations(volume, label=label)
    is_drive = is_drive_mount(mountpoint)
    return FileSystem(
        str(mountpoint),
        operations,
        sector_size=512,
        sectors_per_allocation_unit=1,
        max_component_length=NAME_MAX,
        volume_creation_time=filetime_now(),
        volume_serial_number=0,
        file_info_timeout=1000,
        case_sensitive_search=0,
        case_preserved_names=1,
        unicode_on_disk=1,
        persistent_acls=1,
        post_cleanup_when_modified_only=1,
        um_file_context_is_user_context2=1,
        file_system_name=str(mountpoint),
        reject_irp_prior_to_transact0=not is_drive,
    )


__all__ = ["RamusbOperations", "WinFileContext", "create_file_system"]
