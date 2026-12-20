"""WinFsp backend: serve a :class:`~ramusb.volume.Volume` as a drive letter."""

from __future__ import annotations

import logging
import os
import signal
import threading
from typing import Optional

from ..compat import IS_WINDOWS, is_drive_mount
from ..errors import BackendError
from ..mounts import (
    clear_stop,
    remove_mount_state,
    save_mount_state,
    stop_requested,
)
from ..volume import Volume

LOG = logging.getLogger("ramusb.winfsp")


def winfsp_available() -> tuple:
    """Return ``(available, detail)`` for the WinFsp runtime."""
    if not IS_WINDOWS:
        return False, "WinFsp доступен только в Windows"
    try:
        import winfspy  # noqa: F401 - import validates the DLL/driver
        from winfspy.plumbing.get_winfsp_dir import get_winfsp_bin_dir

        return True, get_winfsp_bin_dir()
    except Exception as exc:  # pragma: no cover - Windows only
        return (
            False,
            "WinFsp не установлен или не найден: %s. Установите WinFsp с "
            "https://winfsp.dev/ и перезапустите ramusb." % exc,
        )


def _normalize_mountpoint(mountpoint: str) -> str:
    text = (mountpoint or "").strip()
    if not text:
        raise BackendError("не указана точка монтирования")
    if is_drive_mount(text):
        return text[0].upper() + ":"
    path = os.path.abspath(os.path.expanduser(text))
    if not os.path.exists(path):
        os.makedirs(path, exist_ok=True)
    if not os.path.isdir(path):
        raise BackendError("%s не является каталогом" % path)
    return path


class WinFspServer:
    """Own a WinFsp file system for the lifetime of a ramusb process."""

    def __init__(
        self,
        volume: Volume,
        mountpoint: str,
        *,
        kind: str = "ram",
        label: Optional[str] = None,
        force: bool = False,
    ) -> None:
        self.volume = volume
        self.kind = kind
        self.label = label or ("ramusb-ram" if kind == "ram" else "ramusb-vram")
        self.force = force
        self.mountpoint = _normalize_mountpoint(mountpoint)
        if is_drive_mount(self.mountpoint):
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
            kernel32.GetDriveTypeW.restype = ctypes.c_uint
            drive = self.mountpoint + "\\"
            if kernel32.GetDriveTypeW(drive) not in (0, 1):
                raise BackendError("диск %s уже используется" % self.mountpoint)
        elif not force:
            try:
                entries = os.listdir(self.mountpoint)
            except OSError as exc:
                raise BackendError(
                    "не удалось прочитать %s: %s" % (self.mountpoint, exc)
                ) from exc
            if entries:
                raise BackendError(
                    "каталог %s не пуст; используйте пустой каталог или --force"
                    % self.mountpoint
                )
        self.fs = None
        self._stop = threading.Event()
        self._unmounted = False
        self._lock = threading.Lock()
        self._previous_handlers = {}

    def start(self) -> None:
        if self._unmounted:
            raise BackendError("накопитель уже остановлен")
        try:
            from .winfsp_ops import create_file_system

            self.fs = create_file_system(self.volume, self.mountpoint, label=self.label)
            self.fs.start()
        except BackendError:
            self.fs = None
            raise
        except Exception as exc:
            if self.fs is not None:
                try:
                    self.fs.stop()
                except Exception:
                    pass
            self.fs = None
            raise BackendError(
                "не удалось смонтировать %s через WinFsp: %s" % (self.mountpoint, exc)
            ) from exc

    def serve(self) -> None:
        """Wait until Ctrl+C or ``ramusb umount`` asks us to stop."""
        main_thread = threading.current_thread() is threading.main_thread()
        if main_thread:
            self._install_signal_handlers()
        try:
            while not self._stop.is_set():
                if stop_requested(self.mountpoint):
                    LOG.info("получен запрос на отмонтирование %s", self.mountpoint)
                    break
                self._stop.wait(0.25)
        finally:
            if main_thread:
                self._restore_signal_handlers()
            self.unmount()

    def _install_signal_handlers(self) -> None:
        def handler(signum, frame):  # noqa: ANN001 - signal handler
            self.request_stop()

        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is None:
                continue
            try:
                self._previous_handlers[signum] = signal.getsignal(signum)
                signal.signal(signum, handler)
            except (ValueError, OSError):  # pragma: no cover
                pass

    def _restore_signal_handlers(self) -> None:
        for signum, previous in list(self._previous_handlers.items()):
            try:
                signal.signal(signum, previous)
            except (ValueError, OSError):  # pragma: no cover
                pass
        self._previous_handlers.clear()

    def request_stop(self) -> None:
        self._stop.set()

    def unmount(self) -> None:
        with self._lock:
            if self._unmounted:
                return
            self._unmounted = True
            self._stop.set()
            if self.fs is not None:
                try:
                    self.fs.stop()
                except Exception as exc:  # pragma: no cover - WinFsp internals
                    LOG.warning("ошибка остановки WinFsp: %s", exc)
                self.fs = None
            remove_mount_state(self.mountpoint)
            clear_stop(self.mountpoint)

    def remember(self, *, size: int, backend: str, **extra) -> None:
        save_mount_state(
            self.mountpoint,
            kind=self.kind,
            backend=backend,
            size=int(size),
            **extra,
        )


__all__ = ["WinFspServer", "winfsp_available"]
