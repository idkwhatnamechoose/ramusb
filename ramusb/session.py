"""Mount orchestration: turn a size and a memory pool into a mounted volume."""

from __future__ import annotations

import os
import signal
import threading
from dataclasses import dataclass
from typing import Optional

from .compat import (
    IS_WINDOWS,
    backend_label,
    default_mountpoint,
    geteuid,
    normalize_mountpoint,
    ram_backend_choices,
    vram_backend,
)
from .detect import Pool
from .devices.base import BLOCK_SIZE
from .errors import BackendError
from .mounts import (
    is_mounted,
    remove_mount_state,
    save_mount_state,
    unmount,
)
from .sizing import format_size, plan_size
from .volume import Volume
from .vram import VramDevice, open_allocator

if not IS_WINDOWS:
    from .backends.tmpfs import mount_tmpfs
    from .fuse.server import FuseServer, fuse_available

MIN_VOLUME_SIZE = BLOCK_SIZE


def select_ram_backend(preferred: str = "auto") -> str:
    """Validate and, for ``auto``, choose a RAM backend for this platform."""
    preferred = (preferred or "auto").lower()
    choices = ram_backend_choices()
    if preferred not in choices:
        raise BackendError(
            "бэкенд %r недоступен на этой платформе (допустимо: %s)"
            % (preferred, ", ".join(choices))
        )
    if preferred != "auto":
        return preferred
    if IS_WINDOWS:
        return "winfsp"
    return "tmpfs" if geteuid() == 0 else "fuse"


def _new_winfsp_server(volume: Volume, path: str, *, kind: str, **kwargs):
    from .windows import WinFspServer, winfsp_available

    available, detail = winfsp_available()
    if not available:
        raise BackendError("WinFsp недоступен: " + detail)
    return WinFspServer(volume, path, kind=kind, **kwargs)


@dataclass
class MountSpec:
    kind: str
    pool: Pool
    size: int
    mountpoint: str
    backend: str = "auto"
    provider: str = "auto"
    lazy: bool = False
    allow_other: bool = False
    force: bool = False
    detach: bool = False
    gpu_index: int = 0


def validate_size(spec_size: str, pool: Pool, reserve: int) -> int:
    """Parse and validate the requested size for a pool; return bytes."""
    available = pool.available_bytes()
    plan = plan_size(
        spec_size,
        available=available,
        reserve=reserve,
        block_size=BLOCK_SIZE,
        minimum=MIN_VOLUME_SIZE,
    )
    return plan.size


class Session:
    """A mounted RAM/VRAM volume."""

    def __init__(
        self,
        *,
        kind: str,
        path: str,
        size: int,
        backend: str,
        server=None,
        volume: Optional[Volume] = None,
        detail: str = "",
    ) -> None:
        self.kind = kind
        self.path = path
        self.size = size
        self.backend = backend
        self.server = server
        self.volume = volume
        self.detail = detail
        self.detached = False
        self._closed = False

    def describe(self) -> str:
        label = "RAM" if self.kind == "ram" else "VRAM"
        parts = [
            "%s-накопитель: %s" % (label, self.path),
            "размер: %s" % format_size(self.size),
            "бэкенд: %s" % backend_label(self.backend),
        ]
        if self.detail:
            parts.append(self.detail)
        return "; ".join(parts)

    def run(self) -> None:
        """Serve the volume (or wait for Ctrl+C for a detached tmpfs) forever."""
        if self.detached:
            return
        if self.server is not None:
            self.server.serve()
        else:
            self._wait_for_signal()

    def _wait_for_signal(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            raise BackendError(
                "ожидание tmpfs-накопителя возможно только в главном потоке"
            )

        def handler(signum, frame):  # noqa: ANN001 - signal handler
            raise KeyboardInterrupt()

        previous = {}
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is None:
                continue
            try:
                previous[signum] = signal.getsignal(signum)
                signal.signal(signum, handler)
            except (ValueError, OSError):  # pragma: no cover
                pass
        try:
            while True:
                signal.pause()
        except KeyboardInterrupt:
            pass
        finally:
            for signum, old in previous.items():
                try:
                    signal.signal(signum, old)
                except (ValueError, OSError):  # pragma: no cover
                    pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.server is not None:
                try:
                    self.server.unmount()
                except BackendError:
                    pass
        finally:
            if self.volume is not None:
                self.volume.close()
            elif not self.detached and is_mounted(self.path):
                try:
                    unmount(self.path)
                except BackendError:
                    pass
            if not self.detached:
                if IS_WINDOWS or not is_mounted(self.path):
                    remove_mount_state(self.path)


def _open_windows_ram(
    size: int,
    path: str,
    *,
    allow_other: bool,
    force: bool,
) -> Session:
    from .devices.memory import MemoryDevice

    volume = Volume(MemoryDevice(size), uid=0, gid=0)
    server = _new_winfsp_server(volume, path, kind="ram", force=force)
    try:
        server.start()
    except Exception:
        volume.close()
        raise
    save_mount_state(server.mountpoint, kind="ram", backend="winfsp", size=size)
    return Session(
        kind="ram",
        path=server.mountpoint,
        size=size,
        backend="winfsp",
        server=server,
        volume=volume,
    )


def _open_linux_ram(
    size: int,
    path: str,
    backend: str,
    *,
    allow_other: bool,
    force: bool,
    detach: bool,
) -> Session:
    if backend == "tmpfs":
        if geteuid() != 0:
            raise BackendError(
                "tmpfs требует root. Запустите команду через sudo или выберите "
                "--backend fuse"
            )
        path = mount_tmpfs(path, size, force=force, kind="ram")
        save_mount_state(path, kind="ram", backend="tmpfs", size=size)
        session = Session(kind="ram", path=path, size=size, backend="tmpfs")
        session.detached = bool(detach)
        return session

    from .devices.memory import MemoryDevice

    device = MemoryDevice(size)
    volume = Volume(device, uid=geteuid(), gid=os.getgid())
    server = FuseServer(
        volume,
        path,
        fsname="ramusb-ram",
        allow_other=allow_other,
        force=force,
    )
    try:
        server.start()
    except Exception:
        volume.close()
        raise
    save_mount_state(server.mountpoint, kind="ram", backend="fuse", size=size)
    return Session(
        kind="ram",
        path=server.mountpoint,
        size=size,
        backend="fuse",
        server=server,
        volume=volume,
    )


def open_ram(
    pool: Pool,
    size: int,
    mountpoint: str,
    backend: str = "auto",
    *,
    allow_other: bool = False,
    force: bool = False,
    detach: bool = False,
) -> Session:
    backend = select_ram_backend(backend)
    path = normalize_mountpoint(mountpoint)
    if IS_WINDOWS:
        if backend != "winfsp":
            raise BackendError("в Windows RAM-накопитель работает только через WinFsp")
        if detach:
            raise BackendError(
                "WinFsp-накопитель живёт, пока работает ramusb; --detach недоступен"
            )
        return _open_windows_ram(size, path, allow_other=allow_other, force=force)
    return _open_linux_ram(
        size,
        path,
        backend,
        allow_other=allow_other,
        force=force,
        detach=detach,
    )


def open_vram(
    pool: Pool,
    size: int,
    mountpoint: str,
    *,
    provider: str = "auto",
    lazy: bool = False,
    allow_other: bool = False,
    force: bool = False,
) -> Session:
    path = normalize_mountpoint(mountpoint)
    backend = vram_backend()
    if IS_WINDOWS:
        from .windows import winfsp_available

        available, detail = winfsp_available()
        if not available:
            raise BackendError(
                "VRAM-накопитель в Windows работает через WinFsp, но он недоступен: "
                + detail
            )
    else:
        available, detail = fuse_available()
        if not available:
            raise BackendError(
                "VRAM-накопитель работает через FUSE, но FUSE недоступен: " + detail
            )

    allocator = open_allocator(provider, pool.index)
    try:
        device = VramDevice(allocator, size, lazy=lazy)
    except Exception:
        allocator.close()
        raise
    volume = Volume(device, uid=geteuid(), gid=os.getgid() if not IS_WINDOWS else 0)
    if IS_WINDOWS:
        server = _new_winfsp_server(volume, path, kind="vram", force=force)
    else:
        server = FuseServer(
            volume,
            path,
            fsname="ramusb-vram",
            allow_other=allow_other,
            force=force,
        )
    try:
        server.start()
    except Exception:
        volume.close()
        raise
    detail = "%s, %s" % (allocator.provider, allocator.device_name)
    if lazy:
        detail += ", ленивое выделение"
    else:
        detail += ", зарезервировано %s VRAM" % format_size(device.reserved_bytes)
    save_mount_state(
        server.mountpoint,
        kind="vram",
        backend=backend,
        size=size,
        provider=allocator.provider,
        device=allocator.device_name,
    )
    return Session(
        kind="vram",
        path=server.mountpoint,
        size=size,
        backend=backend,
        server=server,
        volume=volume,
        detail=detail,
    )


__all__ = [
    "MIN_VOLUME_SIZE",
    "MountSpec",
    "Session",
    "default_mountpoint",
    "open_ram",
    "open_vram",
    "select_ram_backend",
    "validate_size",
]
