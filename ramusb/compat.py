"""Small platform helpers shared by the CLI and the mount backends."""

from __future__ import annotations

import os
import re
import sys

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]?$")


def geteuid() -> int:
    """``os.geteuid`` on POSIX, 0 on Windows (no POSIX uids there)."""
    getter = getattr(os, "geteuid", None)
    return int(getter()) if getter is not None else 0


def is_elevated() -> bool:
    """Whether the current process has administrator/root privileges.

    WinFsp creates drive letters in the caller's DOS device namespace, so a
    volume mounted from an elevated process is invisible to normal Explorer
    and cmd windows.  The GUI uses this to warn users before they mount.
    """
    if not IS_WINDOWS:
        return geteuid() == 0
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # pragma: no cover - unusual Windows setup
        return False


def normalize_mountpoint(path: str) -> str:
    """Canonicalize a mountpoint without destroying Windows drive letters."""
    text = (path or "").strip()
    if not text:
        return text
    if IS_WINDOWS:
        if _DRIVE_RE.match(text):
            return text[0].upper() + ":"
        return os.path.abspath(os.path.expanduser(text))
    return os.path.abspath(os.path.expanduser(text))


def is_drive_mount(path: str) -> bool:
    return bool(_DRIVE_RE.match((path or "").strip()))


def _used_windows_drives() -> set:
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.GetLogicalDrives.argtypes = []
    kernel32.GetLogicalDrives.restype = ctypes.c_uint
    mask = int(kernel32.GetLogicalDrives())
    return {chr(ord("A") + index) for index in range(26) if mask & (1 << index)}


def free_drive_letters() -> list:
    """Return drive letters that are currently free, most convenient first."""
    if not IS_WINDOWS:  # pragma: no cover - only called on Windows
        return []
    used = _used_windows_drives()
    order = "RSTUVWXYZPQONMLKJIHGFED"
    return [letter for letter in order if letter not in used]


def default_mountpoint(kind: str) -> str:
    """Pick a sensible default mountpoint for the current platform."""
    if IS_WINDOWS:
        letters = free_drive_letters()
        return (letters[0] if letters else "R") + ":"
    name = "ramusb-ram" if kind == "ram" else "ramusb-vram"
    if os.access("/mnt", os.W_OK):
        return os.path.join("/mnt", name)
    return os.path.join(os.path.expanduser("~"), name)


def backend_label(backend: str) -> str:
    return {
        "tmpfs": "tmpfs (ядро, нужен root)",
        "fuse": "FUSE (без root)",
        "winfsp": "WinFsp (нужен драйвер WinFsp)",
    }.get(backend, backend)


def ram_backend_choices() -> list:
    return ["auto", "winfsp"] if IS_WINDOWS else ["auto", "tmpfs", "fuse"]


def vram_backend() -> str:
    return "winfsp" if IS_WINDOWS else "fuse"


__all__ = [
    "IS_LINUX",
    "IS_WINDOWS",
    "backend_label",
    "default_mountpoint",
    "free_drive_letters",
    "geteuid",
    "is_drive_mount",
    "is_elevated",
    "normalize_mountpoint",
    "ram_backend_choices",
    "vram_backend",
]
