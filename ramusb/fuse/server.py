"""Single threaded FUSE server.

ramusb implements the kernel protocol itself instead of depending on libfuse.
That keeps installation trivial (no ``libfuse2``/``libfuse3-dev`` needed) and
works on distributions that only ship the fusermount helper.
"""

from __future__ import annotations

import array
import ctypes
import errno
import logging
import os
import select
import shutil
import socket
import stat
import struct
import subprocess
import threading
import time
from typing import Optional, Tuple

from ..errors import BackendError, FSError, StorageError
from ..mounts import is_mounted
from ..volume import Volume
from . import protocol as proto

LOG = logging.getLogger("ramusb.fuse")

_MS_NOSUID = 2
_MS_NODEV = 4


def _find_fusermount() -> Optional[str]:
    return shutil.which("fusermount3") or shutil.which("fusermount")


def fuse_available() -> Tuple[bool, str]:
    """Check whether this system can mount a FUSE filesystem at all."""
    if not os.path.exists("/dev/fuse"):
        return False, "устройство /dev/fuse отсутствует (загрузите модуль fuse)"
    if not os.access("/dev/fuse", os.R_OK | os.W_OK):
        return False, "нет прав на /dev/fuse"
    tool = _find_fusermount()
    if tool:
        return True, tool
    if os.geteuid() == 0:
        return True, "прямое монтирование (root, fusermount не найден)"
    return False, "не найден fusermount3/fusermount (установите пакет fuse3)"


class FuseServer:
    """Serve a :class:`~ramusb.volume.Volume` as a FUSE filesystem."""

    def __init__(
        self,
        volume: Volume,
        mountpoint: str,
        *,
        fsname: str = "ramusb",
        subtype: str = "ramusb",
        allow_other: bool = False,
        force: bool = False,
        max_read: int = 1 << 20,
    ) -> None:
        self.volume = volume
        self.mountpoint = os.path.abspath(os.path.expanduser(mountpoint))
        self.fsname = fsname
        self.subtype = subtype
        self.allow_other = allow_other
        self.force = force
        self.max_read = max_read
        self.fd: Optional[int] = None
        self.mounted = False
        self._fusermount: Optional[str] = None
        self._destroyed = False
        self._buffer_size = max(proto.MAX_WRITE + 4096, 1 << 20)
        self._previous_handlers = {}
        self._serving_thread: Optional[threading.Thread] = None
        self._stop_read: Optional[int] = None
        self._stop_write: Optional[int] = None

    # ------------------------------------------------------------------ mount
    def _prepare_mountpoint(self) -> None:
        path = self.mountpoint
        # Check the mount table first: stat()ing a stale FUSE mount blocks.
        if is_mounted(path):
            raise BackendError("%s уже является точкой монтирования" % path)
        if os.path.exists(path) and not os.path.isdir(path):
            raise BackendError("точка монтирования %s не является каталогом" % path)
        if not os.path.exists(path):
            try:
                os.makedirs(path, exist_ok=True)
            except OSError as exc:
                raise BackendError(
                    "не удалось создать точку монтирования %s: %s" % (path, exc)
                ) from exc
        # Canonicalize only now: the path is not mounted, so realpath() is safe.
        path = os.path.realpath(path)
        self.mountpoint = path
        if not os.access(path, os.W_OK | os.X_OK):
            raise BackendError("нет прав на запись в %s" % path)
        if not self.force:
            try:
                entries = os.listdir(path)
            except OSError as exc:
                raise BackendError("не удалось прочитать %s: %s" % (path, exc)) from exc
            if entries:
                raise BackendError(
                    "каталог %s не пуст (содержимое будет скрыто); "
                    "используйте пустой каталог или --force" % path
                )

    def _mount_options(self) -> str:
        options = [
            "fsname=%s" % self.fsname,
            "subtype=%s" % self.subtype,
            "nodev",
            "nosuid",
            "default_permissions",
        ]
        if self.allow_other:
            options.append("allow_other")
        return ",".join(options)

    def _mount_with_fusermount(self, tool: str) -> int:
        parent_socket, child_socket = socket.socketpair(
            socket.AF_UNIX, socket.SOCK_STREAM
        )
        env = dict(os.environ)
        env["_FUSE_COMMFD"] = str(child_socket.fileno())
        command = [tool, "-o", self._mount_options(), "--", self.mountpoint]
        try:
            process = subprocess.Popen(
                command,
                env=env,
                pass_fds=(child_socket.fileno(),),
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            parent_socket.close()
            child_socket.close()
            raise BackendError("не удалось запустить %s: %s" % (tool, exc)) from exc
        child_socket.close()
        fd: Optional[int] = None
        try:
            _message, ancillary, _flags, _address = parent_socket.recvmsg(
                1, socket.CMSG_SPACE(4)
            )
            if ancillary:
                fds = array.array("i")
                fds.frombytes(ancillary[0][2])
                if fds:
                    fd = fds[0]
        except OSError as exc:
            LOG.debug("не удалось получить fd от fusermount: %s", exc)
        finally:
            parent_socket.close()

        if fd is None:
            try:
                _out, err = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                process.kill()
                _out, err = b"", b""
            message = (err or b"").decode("utf-8", "replace").strip()
            raise BackendError(
                "fusermount не смог смонтировать %s%s"
                % (self.mountpoint, (": " + message) if message else "")
            )

        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - helper hangs
            LOG.debug("fusermount всё ещё работает после передачи fd")
        if process.returncode not in (0, None):
            os.close(fd)
            message = (process.stderr.read() if process.stderr else b"").decode(
                "utf-8", "replace"
            )
            raise BackendError(
                "fusermount завершился с кодом %s%s"
                % (process.returncode, (": " + message.strip()) if message else "")
            )
        return fd

    def _mount_direct(self) -> int:
        """Mount as root without fusermount (fallback)."""
        try:
            fd = os.open("/dev/fuse", os.O_RDWR)
        except OSError as exc:
            raise BackendError("не удалось открыть /dev/fuse: %s" % exc) from exc
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.mount.restype = ctypes.c_int
        libc.mount.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_ulong,
            ctypes.c_char_p,
        ]
        options = "fd=%d,rootmode=%o,user_id=%d,group_id=%d" % (
            fd,
            stat.S_IFDIR | 0o755,
            os.geteuid(),
            os.getegid(),
        )
        options += ",default_permissions"
        if self.allow_other:
            options += ",allow_other"
        result = libc.mount(
            self.fsname.encode(),
            self.mountpoint.encode(),
            ("fuse.%s" % self.subtype).encode(),
            _MS_NOSUID | _MS_NODEV,
            options.encode(),
        )
        if result != 0:
            error = ctypes.get_errno()
            os.close(fd)
            raise BackendError(
                "mount(2) не смонтировал %s: %s" % (self.mountpoint, os.strerror(error))
            )
        return fd

    def start(self) -> None:
        """Mount the filesystem, but do not serve requests yet."""
        if self.mounted:
            return
        self._prepare_mountpoint()
        tool = _find_fusermount()
        self._fusermount = tool
        if tool:
            fd = self._mount_with_fusermount(tool)
        elif os.geteuid() == 0:
            fd = self._mount_direct()
        else:
            raise BackendError(
                "для FUSE нужен fusermount3 (пакет fuse3) или права root"
            )
        if not is_mounted(self.mountpoint):  # pragma: no cover - kernel race
            os.close(fd)
            raise BackendError("монтирование %s не удалось" % self.mountpoint)
        self.fd = fd
        self.mounted = True
        LOG.debug("смонтировано %s (fd=%d)", self.mountpoint, fd)

    # ---------------------------------------------------------------- serving
    def _install_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return

        def handler(signum, frame):  # noqa: ANN001 - signal handler signature
            # Writing to a pipe is async-signal-safe; the serve loop wakes up
            # via select() and performs an orderly shutdown.
            self.request_stop()

        import signal

        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            try:
                self._previous_handlers[signum] = signal.getsignal(signum)
                signal.signal(signum, handler)
            except (ValueError, OSError):  # pragma: no cover - non-main threads
                pass

    def request_stop(self) -> None:
        """Ask the serve loop to stop (safe from signal handlers and threads)."""
        if self._stop_write is None:
            self._destroyed = True
            return
        try:
            os.write(self._stop_write, b"x")
        except OSError:  # pragma: no cover - pipe full or already closed
            pass

    def _restore_signal_handlers(self) -> None:
        import signal

        for signum, previous in list(self._previous_handlers.items()):
            try:
                signal.signal(signum, previous)
            except (ValueError, OSError):  # pragma: no cover
                pass
        self._previous_handlers.clear()

    def serve(self) -> None:
        """Serve requests until unmounted (Ctrl+C also unmounts)."""
        self._serving_thread = threading.current_thread()
        self._destroyed = False
        self._stop_read, self._stop_write = os.pipe()
        os.set_blocking(self._stop_write, False)
        # Install handlers before mounting so an early Ctrl+C still cleans up.
        self._install_signal_handlers()
        try:
            self.start()
            while not self._destroyed:
                try:
                    readable, _, _ = select.select([self.fd, self._stop_read], [], [])
                except InterruptedError:  # pragma: no cover - PEP 475 retries
                    continue
                except OSError as exc:
                    if exc.errno in (errno.EBADF, errno.EINVAL):
                        break
                    raise
                if self._stop_read in readable:
                    break
                if self.fd not in readable:
                    continue
                try:
                    data = os.read(self.fd, self._buffer_size)  # type: ignore[arg-type]
                except InterruptedError:  # pragma: no cover
                    continue
                except OSError as exc:
                    if exc.errno in (
                        errno.ENODEV,
                        errno.EBADF,
                        errno.EINVAL,
                        errno.ENOTCONN,
                    ):
                        break
                    raise
                if not data:
                    break
                self._handle(data)
        finally:
            self._restore_signal_handlers()
            self._serving_thread = None
            self._close_stop_pipe()
            self._close_fd()
            try:
                self.unmount()
            except BackendError as exc:  # pragma: no cover - e.g. busy mount
                LOG.warning("не удалось отмонтировать %s: %s", self.mountpoint, exc)

    def _close_stop_pipe(self) -> None:
        for name in ("_stop_read", "_stop_write"):
            fd = getattr(self, name)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:  # pragma: no cover
                    pass
                setattr(self, name, None)

    # ------------------------------------------------------------- dispatching
    def _reply(self, unique: int, payload: bytes = b"") -> None:
        if self.fd is None or unique == 0:
            return
        header = proto.OUT_HEADER.pack(proto.OUT_HEADER.size + len(payload), 0, unique)
        try:
            os.write(self.fd, header + payload)
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENODEV, errno.EBADF):
                LOG.warning("не удалось отправить ответ FUSE: %s", exc)

    def _reply_error(self, unique: int, error: int) -> None:
        if self.fd is None or unique == 0:
            return
        try:
            os.write(
                self.fd,
                proto.OUT_HEADER.pack(proto.OUT_HEADER.size, -int(error), unique),
            )
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENODEV, errno.EBADF):
                LOG.warning("не удалось отправить ошибку FUSE: %s", exc)

    def _handle(self, data: bytes) -> None:
        if len(data) < proto.IN_HEADER.size:
            return
        try:
            length, opcode, unique, nodeid, uid, gid, _pid, _padding = (
                proto.IN_HEADER.unpack_from(data)
            )
        except struct.error:  # pragma: no cover
            return
        if length < proto.IN_HEADER.size or length > len(data):
            length = len(data)
        payload = data[proto.IN_HEADER.size : length]
        try:
            keep_serving = self._dispatch(opcode, unique, nodeid, uid, gid, payload)
        except FSError as exc:
            self._reply_error(unique, exc.errno)
        except StorageError as exc:
            self._reply_error(unique, exc.errno or errno.ENOSPC)
        except OSError as exc:
            self._reply_error(unique, exc.errno or errno.EIO)
        except Exception:  # pragma: no cover - never kill the filesystem thread
            LOG.exception("ошибка при обработке FUSE-запроса (opcode=%d)", opcode)
            self._reply_error(unique, errno.EIO)
        else:
            if keep_serving is False:
                self._destroyed = True

    @staticmethod
    def _name(payload: bytes, offset: int = 0) -> str:
        raw = payload[offset:]
        end = raw.find(b"\0")
        if end >= 0:
            raw = raw[:end]
        return raw.decode("utf-8", "surrogateescape")

    def _dispatch(
        self,
        opcode: int,
        unique: int,
        nodeid: int,
        uid: int,
        gid: int,
        payload: bytes,
    ) -> Optional[bool]:
        volume = self.volume

        if opcode == proto.FUSE_INIT:
            try:
                major, minor, max_readahead, _flags = struct.unpack_from(
                    "<IIII", payload
                )
            except struct.error:
                major, minor, max_readahead = proto.FUSE_KERNEL_VERSION, 0, 0
            if major < proto.FUSE_KERNEL_VERSION:
                self._reply_error(unique, errno.EPROTO)
                return False
            self._reply(unique, proto.pack_init_out(minor, max_readahead))
            LOG.debug("INIT: kernel ABI %d.%d", major, minor)

        elif opcode == proto.FUSE_DESTROY:
            self._reply(unique)
            return False

        elif opcode in (proto.FUSE_FORGET, proto.FUSE_INTERRUPT):
            return True

        elif opcode == proto.FUSE_BATCH_FORGET:
            return True

        elif opcode == proto.FUSE_GETATTR:
            node = volume.get(nodeid)
            self._reply(unique, proto.pack_attr_out(node, volume))

        elif opcode == proto.FUSE_LOOKUP:
            name = self._name(payload)
            node = volume.lookup(nodeid, name)
            self._reply(unique, proto.pack_entry(node, volume))

        elif opcode == proto.FUSE_SETATTR:
            fields = proto.SETATTR_IN.unpack_from(payload)
            (
                valid,
                _padding,
                _fh,
                size,
                _lock_owner,
                atime,
                mtime,
                ctime,
                atime_ns,
                mtime_ns,
                ctime_ns,
                mode,
                _unused4,
                uid_value,
                gid_value,
                _unused5,
            ) = fields
            kwargs = {}
            if valid & proto.FATTR_SIZE:
                kwargs["size"] = size
            if valid & proto.FATTR_MODE:
                kwargs["mode"] = mode & 0o7777
            if valid & proto.FATTR_UID:
                kwargs["uid"] = uid_value
            if valid & proto.FATTR_GID:
                kwargs["gid"] = gid_value
            now = time.time()
            if valid & proto.FATTR_ATIME_NOW:
                kwargs["atime"] = now
            elif valid & proto.FATTR_ATIME:
                kwargs["atime"] = atime + atime_ns / 1e9
            if valid & proto.FATTR_MTIME_NOW:
                kwargs["mtime"] = now
            elif valid & proto.FATTR_MTIME:
                kwargs["mtime"] = mtime + mtime_ns / 1e9
            if valid & proto.FATTR_CTIME:
                kwargs["ctime"] = ctime + ctime_ns / 1e9
            volume.setattr(nodeid, **kwargs)
            node = volume.get(nodeid)
            self._reply(unique, proto.pack_attr_out(node, volume))

        elif opcode == proto.FUSE_OPEN:
            node = volume.get(nodeid)
            if node.is_dir:
                raise FSError(errno.EISDIR)
            self._reply(unique, proto.pack_open(node.ino))

        elif opcode == proto.FUSE_OPENDIR:
            node = volume.get(nodeid)
            if not node.is_dir:
                raise FSError(errno.ENOTDIR)
            self._reply(unique, proto.pack_open(node.ino))

        elif opcode == proto.FUSE_CREATE:
            flags, mode, _umask, _padding = proto.CREATE_IN.unpack_from(payload)
            name = self._name(payload, proto.CREATE_IN.size)
            node = volume.create(nodeid, name, mode & 0o7777, uid=uid, gid=gid)
            self._reply(
                unique, proto.pack_entry(node, volume) + proto.pack_open(node.ino)
            )

        elif opcode == proto.FUSE_MKNOD:
            mode, _rdev, _umask, _padding = proto.MKNOD_IN.unpack_from(payload)
            if not stat.S_ISREG(mode):
                raise FSError(errno.ENOSYS)
            name = self._name(payload, proto.MKNOD_IN.size)
            node = volume.create(nodeid, name, mode & 0o7777, uid=uid, gid=gid)
            self._reply(unique, proto.pack_entry(node, volume))

        elif opcode == proto.FUSE_MKDIR:
            mode, _umask = proto.MKDIR_IN.unpack_from(payload)
            name = self._name(payload, proto.MKDIR_IN.size)
            node = volume.mkdir(nodeid, name, mode & 0o7777, uid=uid, gid=gid)
            self._reply(unique, proto.pack_entry(node, volume))

        elif opcode == proto.FUSE_UNLINK:
            volume.unlink(nodeid, self._name(payload))
            self._reply(unique)

        elif opcode == proto.FUSE_RMDIR:
            volume.rmdir(nodeid, self._name(payload))
            self._reply(unique)

        elif opcode in (proto.FUSE_RENAME, proto.FUSE_RENAME2):
            if opcode == proto.FUSE_RENAME:
                (newdir,) = proto.RENAME_IN.unpack_from(payload)
                name_offset = proto.RENAME_IN.size
                flags = 0
            else:
                newdir, flags, _padding = proto.RENAME2_IN.unpack_from(payload)
                name_offset = proto.RENAME2_IN.size
            old_name = self._name(payload, name_offset)
            new_name = self._name(
                payload,
                name_offset + len(old_name.encode("utf-8", "surrogateescape")) + 1,
            )
            volume.rename(nodeid, old_name, newdir, new_name, flags)
            self._reply(unique)

        elif opcode == proto.FUSE_READ:
            _fh, offset, size, _read_flags, _lock_owner, _flags, _padding = (
                proto.READ_IN.unpack_from(payload)
            )
            size = min(size, self.max_read)
            data = volume.read(nodeid, offset, size)
            self._reply(unique, data)

        elif opcode == proto.FUSE_WRITE:
            _fh, offset, size, _write_flags, _lock_owner, _flags, _padding = (
                proto.WRITE_IN.unpack_from(payload)
            )
            data = payload[proto.WRITE_IN.size : proto.WRITE_IN.size + size]
            written = volume.write(nodeid, offset, data)
            self._reply(unique, proto.pack_write_out(written))

        elif opcode == proto.FUSE_READDIR:
            _fh, offset, size, _read_flags, _lock_owner, _flags, _padding = (
                proto.READ_IN.unpack_from(payload)
            )
            node = volume.get(nodeid)
            if not node.is_dir:
                raise FSError(errno.ENOTDIR)
            entries = [(".", node.ino, "dir"), ("..", node.parent, "dir")]
            entries.extend(volume.list_dir(node.ino))
            chunks = []
            total = 0
            index = int(offset)
            while index < len(entries):
                name, ino, kind = entries[index]
                packed = proto.pack_dirent(ino, index + 1, name, kind)
                if total + len(packed) > size:
                    break
                chunks.append(packed)
                total += len(packed)
                index += 1
            self._reply(unique, b"".join(chunks))

        elif opcode in (
            proto.FUSE_RELEASE,
            proto.FUSE_RELEASEDIR,
            proto.FUSE_FLUSH,
            proto.FUSE_FSYNC,
            proto.FUSE_FSYNCDIR,
            proto.FUSE_ACCESS,
        ):
            self._reply(unique)

        elif opcode == proto.FUSE_STATFS:
            self._reply(unique, proto.pack_statfs(volume.statfs()))

        elif opcode in (
            proto.FUSE_GETXATTR,
            proto.FUSE_LISTXATTR,
            proto.FUSE_SETXATTR,
            proto.FUSE_REMOVEXATTR,
        ):
            self._reply_error(unique, errno.ENOSYS)

        elif opcode == proto.FUSE_READLINK:
            self._reply_error(unique, errno.EINVAL)

        else:
            self._reply_error(unique, errno.ENOSYS)

        return True

    # ---------------------------------------------------------------- cleanup
    def _close_fd(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:  # pragma: no cover
                pass
            self.fd = None

    def unmount(self, lazy: bool = False) -> None:
        """Unmount the filesystem (idempotent)."""
        if not is_mounted(self.mountpoint):
            self.mounted = False
            return
        tool = self._fusermount or _find_fusermount()
        errors = []
        if tool:
            command = [tool, "-u"]
            if lazy:
                command.append("-z")
            command.append(self.mountpoint)
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            if result.returncode == 0:
                self.mounted = False
                return
            errors.append(
                result.stderr.decode("utf-8", "replace").strip()
                or "%s: код %d" % (tool, result.returncode)
            )
        if os.geteuid() == 0:
            command = ["umount"] + (["-l"] if lazy else []) + [self.mountpoint]
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            if result.returncode == 0:
                self.mounted = False
                return
            errors.append(
                result.stderr.decode("utf-8", "replace").strip()
                or "umount: код %d" % result.returncode
            )
        if not is_mounted(self.mountpoint):
            self.mounted = False
            return
        raise BackendError(
            "не удалось отмонтировать %s: %s"
            % (self.mountpoint, "; ".join(errors) or "неизвестная ошибка")
        )
