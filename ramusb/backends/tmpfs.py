"""Native tmpfs RAM disk backend."""

from __future__ import annotations

import json
import os
import subprocess
import time

from .. import __version__
from ..errors import BackendError
from ..mounts import MARKER_NAME, is_mounted
from ..sizing import format_size


def _prepare_mountpoint(mountpoint: str, force: bool) -> str:
    path = os.path.abspath(os.path.expanduser(mountpoint))
    if is_mounted(path):
        raise BackendError("%s уже является точкой монтирования" % path)
    if os.path.exists(path) and not os.path.isdir(path):
        raise BackendError("%s не является каталогом" % path)
    if not os.path.exists(path):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            raise BackendError("не удалось создать %s: %s" % (path, exc)) from exc
    path = os.path.realpath(path)
    if not force:
        try:
            entries = os.listdir(path)
        except OSError as exc:
            raise BackendError("не удалось прочитать %s: %s" % (path, exc)) from exc
        if entries:
            raise BackendError(
                "каталог %s не пуст; выберите пустой каталог или используйте --force"
                % path
            )
    return path


def _write_marker(path: str, size: int, kind: str, backend: str) -> None:
    payload = {
        "tool": "ramusb",
        "version": __version__,
        "kind": kind,
        "backend": backend,
        "size": int(size),
        "created": int(time.time()),
    }
    marker_path = os.path.join(path, MARKER_NAME)
    try:
        with open(marker_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.chmod(marker_path, 0o644)
    except OSError:
        # The disk stays usable without the marker.
        pass


def mount_tmpfs(
    mountpoint: str,
    size: int,
    *,
    force: bool = False,
    mode: int = 0o777,
    kind: str = "ram",
) -> str:
    """Mount a tmpfs of exactly ``size`` bytes and return the mountpoint."""
    if size <= 0:
        raise BackendError("размер tmpfs должен быть больше нуля")
    path = _prepare_mountpoint(mountpoint, force)
    options = "size=%d,mode=%04o,nosuid,nodev" % (size, mode)
    command = ["mount", "-t", "tmpfs", "-o", options, "ramusb-ram", path]
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise BackendError("не удалось выполнить mount: %s" % exc) from exc
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        hint = ""
        if os.geteuid() != 0:
            hint = (
                "\nДля tmpfs нужны права root. Запустите через sudo "
                "(sudo ramusb mount ram --size %s) или используйте "
                "--backend fuse (без root)." % format_size(size)
            )
        raise BackendError(
            "mount -t tmpfs не удался: %s%s"
            % (message or ("код %d" % result.returncode), hint)
        )
    if not is_mounted(path):  # pragma: no cover - unusual kernel state
        raise BackendError("tmpfs не появился в таблице монтирования")
    _write_marker(path, size, kind, "tmpfs")
    return path


def autodetect_backend(preferred: str = "auto") -> str:
    """Choose ``tmpfs`` when running as root, ``fuse`` otherwise."""
    preferred = (preferred or "auto").lower()
    if preferred not in ("auto", "tmpfs", "fuse"):
        raise BackendError("неизвестный бэкенд %r (auto, tmpfs, fuse)" % preferred)
    if preferred != "auto":
        return preferred
    return "tmpfs" if os.geteuid() == 0 else "fuse"


def describe_backend(backend: str) -> str:
    return "tmpfs (ядро, нужен root)" if backend == "tmpfs" else "FUSE (без root)"
