"""Exception types shared by the ramusb package."""

from __future__ import annotations

import errno as _errno
from typing import Optional


class RamusbError(Exception):
    """Base class for all ramusb errors (shown to the user without traceback)."""

    exit_code = 1


class SizeError(RamusbError):
    """Raised when a requested size is invalid or exceeds the available memory."""

    exit_code = 2


class BackendError(RamusbError):
    """Raised when a storage backend (tmpfs, FUSE, CUDA, OpenCL) cannot be used."""

    exit_code = 3


class StorageError(RamusbError):
    """Raised by a storage device when an I/O or allocation operation fails."""

    def __init__(self, message: str, errno: Optional[int] = None) -> None:
        super().__init__(message)
        self.errno = errno if errno is not None else _errno.EIO


class FSError(Exception):
    """A filesystem-level error carrying a POSIX errno.

    The FUSE layer translates this into a negative errno reply; unit tests can
    assert on ``.errno`` directly.
    """

    def __init__(self, errno: int, message: str = "") -> None:
        super().__init__(message or _errno.errorcode.get(errno, str(errno)))
        self.errno = errno
