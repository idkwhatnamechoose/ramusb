"""Inspect and unmount ramusb filesystems via /proc/self/mounts."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import List, Optional

from .compat import IS_WINDOWS, geteuid, is_drive_mount, normalize_mountpoint
from .errors import BackendError

MARKER_NAME = ".ramusb.json"
STATE_VERSION = 1


def _state_dir() -> str:
    candidates = []
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        candidates.append(os.path.join(runtime, "ramusb"))
    candidates.append(os.path.join(tempfile.gettempdir(), "ramusb-%d" % geteuid()))
    errors = []
    for base in candidates:
        try:
            os.makedirs(base, mode=0o700, exist_ok=True)
            return base
        except OSError as exc:
            errors.append(str(exc))
    raise OSError("; ".join(errors) or "state directory is unavailable")


def _state_path(mountpoint: str) -> str:
    digest = hashlib.sha1(mountpoint.encode("utf-8", "surrogateescape")).hexdigest()
    return os.path.join(_state_dir(), digest + ".json")


def _stop_path(mountpoint: str) -> str:
    return _state_path(mountpoint) + ".stop"


def request_stop(mountpoint: str) -> None:
    """Ask a serving ramusb process to unmount gracefully (Windows)."""
    try:
        with open(_stop_path(mountpoint), "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except OSError:
        pass


def stop_requested(mountpoint: str) -> bool:
    try:
        return os.path.exists(_stop_path(mountpoint))
    except OSError:
        return False


def clear_stop(mountpoint: str) -> None:
    try:
        os.unlink(_stop_path(mountpoint))
    except OSError:
        pass


def save_mount_state(mountpoint: str, **data) -> None:
    """Remember metadata about a mount so ``ramusb status`` can show it."""
    clear_stop(mountpoint)
    payload = {
        "tool": "ramusb",
        "version": STATE_VERSION,
        "path": mountpoint,
        "pid": os.getpid(),
        "created": int(time.time()),
    }
    payload.update(data)
    try:
        target = _state_path(mountpoint)
    except OSError:
        return
    temporary = target + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def remove_mount_state(mountpoint: str) -> None:
    clear_stop(mountpoint)
    try:
        os.unlink(_state_path(mountpoint))
    except OSError:
        pass


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        process = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not process:
            return False
        try:
            return kernel32.WaitForSingleObject(process, 0) == 0x102  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(process)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _windows_dir_is_mount(path: str) -> bool:
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetFileAttributesW.restype = ctypes.c_uint
    attributes = int(kernel32.GetFileAttributesW(path))
    if attributes == 0xFFFFFFFF:
        return False
    return bool(attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def _windows_mount_alive(mountpoint: str, state=None) -> bool:
    path = (mountpoint or "").strip()
    if not path:
        return False
    if is_drive_mount(path):
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetDriveTypeW.restype = ctypes.c_uint
        drive = path.rstrip("\\/") + "\\"
        if kernel32.GetDriveTypeW(drive) in (0, 1):  # UNKNOWN / NO_ROOT_DIR
            return False
    elif not os.path.isdir(path):
        return False
    elif state is None and not _windows_dir_is_mount(path):
        return False
    if state is not None and "pid" in state and not _pid_alive(state.get("pid")):
        return False
    return True


def _mount_alive(mountpoint: str, state=None) -> bool:
    if IS_WINDOWS:
        return _windows_mount_alive(mountpoint, state)
    return is_mounted(mountpoint)


def _state_for_path(states: dict, path: str) -> Optional[str]:
    target = normalize_mountpoint(path)
    if target in states:
        return target
    for known in states:
        if os.path.normcase(known) == os.path.normcase(target):
            return known
    return None


def _unmount_windows(path: str, lazy: bool = False) -> None:
    target = normalize_mountpoint(path)
    states = load_mount_states()
    key = _state_for_path(states, target)
    if key is None:
        if not _windows_mount_alive(target):
            raise BackendError("%s не является точкой монтирования" % target)
        raise BackendError(
            "%s смонтирован не программой ramusb; остановите обслуживающий процесс "
            "вручную" % target
        )
    state = states[key]
    request_stop(key)
    deadline = time.time() + 10
    while time.time() < deadline:
        states = load_mount_states()
        if key not in states:
            remove_mount_state(key)
            return
        time.sleep(0.1)
    pid = state.get("pid")
    if pid and _pid_alive(pid):
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    deadline = time.time() + 5
    while time.time() < deadline:
        if not _windows_mount_alive(key, state):
            remove_mount_state(key)
            return
        time.sleep(0.1)
    remove_mount_state(key)
    if _windows_mount_alive(key, state):
        raise BackendError(
            "не удалось отмонтировать %s: процесс %s не завершился"
            % (key, state.get("pid"))
        )


def load_mount_states() -> dict:
    """Return ``{mountpoint: metadata}`` and drop records for gone mounts."""
    states = {}
    directory = None
    try:
        directory = _state_dir()
        names = os.listdir(directory)
    except OSError:
        return states
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("tool") != "ramusb":
            continue
        mountpoint = data.get("path")
        if not isinstance(mountpoint, str) or not (
            os.path.isabs(mountpoint) or is_drive_mount(mountpoint)
        ):
            continue
        if not _mount_alive(mountpoint, data):
            try:
                os.unlink(path)
            except OSError:
                pass
            continue
        states[mountpoint] = data
    return states


def _unescape(value: str) -> str:
    for escaped, char in (
        ("\\040", " "),
        ("\\011", "\t"),
        ("\\012", "\n"),
        ("\\134", "\\"),
    ):
        value = value.replace(escaped, char)
    return value


@dataclass(frozen=True)
class MountEntry:
    source: str
    target: str
    fstype: str
    options: str


def _normalize(path: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(path)))


def mount_entries() -> List[MountEntry]:
    """Parse /proc/self/mounts without touching the mounted filesystems."""
    if IS_WINDOWS:
        return []
    entries: List[MountEntry] = []
    try:
        with open(
            "/proc/self/mounts", "r", encoding="utf-8", errors="replace"
        ) as handle:
            for line in handle:
                parts = line.split()
                if len(parts) >= 4:
                    entries.append(
                        MountEntry(
                            source=_unescape(parts[0]),
                            target=_normalize(_unescape(parts[1])),
                            fstype=parts[2],
                            options=parts[3],
                        )
                    )
    except OSError:
        pass
    return entries


def find_mount(path: str) -> Optional[MountEntry]:
    target = _normalize(path)
    for entry in mount_entries():
        if entry.target == target:
            return entry
    return None


def is_mounted(path: str) -> bool:
    """True if ``path`` is a mount point.

    Implemented through /proc/self/mounts because ``os.path.ismount`` stats the
    path, which blocks on a FUSE mount whose server is not answering (during
    mount setup or after it exited).
    """
    if IS_WINDOWS:
        return _windows_mount_alive(path)
    return find_mount(path) is not None


def mount_type(path: str) -> Optional[str]:
    entry = find_mount(path)
    return entry.fstype if entry else None


def _fusermount() -> Optional[str]:
    return shutil.which("fusermount3") or shutil.which("fusermount")


def unmount(path: str, lazy: bool = False) -> None:
    """Unmount a ramusb (or any) filesystem with helpful error messages."""
    if IS_WINDOWS:
        _unmount_windows(path, lazy)
        return
    entry = find_mount(path)
    if entry is None:
        raise BackendError("%s не является точкой монтирования" % _normalize(path))
    target = entry.target
    errors: List[str] = []

    if entry.fstype.startswith("fuse"):
        tool = _fusermount()
        if tool:
            command = [tool, "-u"]
            if lazy:
                command.append("-z")
            command.append(target)
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            if result.returncode == 0 or not is_mounted(target):
                remove_mount_state(target)
                return
            errors.append(
                result.stderr.decode("utf-8", "replace").strip()
                or "%s: код %d" % (tool, result.returncode)
            )

    command = ["umount"]
    if lazy:
        command.append("-l")
    command.append(target)
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode == 0 or not is_mounted(target):
        remove_mount_state(target)
        return
    errors.append(
        result.stderr.decode("utf-8", "replace").strip()
        or "umount: код %d" % result.returncode
    )
    hint = ""
    if geteuid() != 0:
        hint = " (для tmpfs может понадобиться sudo)"
    raise BackendError(
        "не удалось отмонтировать %s: %s%s" % (target, "; ".join(errors), hint)
    )


@dataclass
class RamusbMount:
    path: str
    kind: str
    backend: str
    size: Optional[int]
    source: str


def _read_marker(target: str) -> Optional[dict]:
    try:
        with open(os.path.join(target, MARKER_NAME), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def ramusb_mounts() -> List[RamusbMount]:
    """List ramusb filesystems that are currently mounted."""
    result: List[RamusbMount] = []
    states = load_mount_states()
    if IS_WINDOWS:
        for path, state in states.items():
            result.append(
                RamusbMount(
                    path=path,
                    kind=str(state.get("kind", "ram")),
                    backend=str(state.get("backend", "winfsp")),
                    size=state.get("size"),
                    source="winfsp",
                )
            )
        result.sort(key=lambda item: item.path)
        return result
    for entry in mount_entries():
        if entry.fstype.startswith("fuse.ramusb") or (
            entry.fstype == "fuse" and entry.source.startswith("ramusb")
        ):
            kind = "vram" if "vram" in entry.source else "ram"
            state = states.get(entry.target, {})
            result.append(
                RamusbMount(
                    path=entry.target,
                    kind=kind,
                    backend="fuse",
                    size=state.get("size"),
                    source=entry.source,
                )
            )
        elif entry.fstype == "tmpfs":
            marker = _read_marker(entry.target)
            state = states.get(entry.target, {})
            metadata = marker if marker and marker.get("tool") == "ramusb" else state
            if metadata:
                result.append(
                    RamusbMount(
                        path=entry.target,
                        kind=str(metadata.get("kind", "ram")),
                        backend=str(metadata.get("backend", "tmpfs")),
                        size=metadata.get("size"),
                        source=entry.source,
                    )
                )
    result.sort(key=lambda item: item.path)
    return result
