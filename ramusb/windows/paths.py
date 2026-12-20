"""Helpers for WinFsp paths and Windows FILETIME values (pure Python)."""

from __future__ import annotations

from typing import List

FILETIME_EPOCH = 116444736000000000
_HUNDRED_NS = 10_000_000


def split_path(path: str) -> List[str]:
    """Turn a WinFsp path such as ``\\dir\\file`` into components.

    ``.`` components are ignored and ``..`` is resolved lexically.  A path that
    escapes the volume root is rejected with :class:`ValueError`.
    """
    text = (path or "").replace("/", "\\")
    parts: List[str] = []
    for component in text.split("\\"):
        if component in ("", "."):
            continue
        if component == "..":
            if not parts:
                raise ValueError("path escapes the volume root")
            parts.pop()
            continue
        parts.append(component)
    return parts


def unix_to_filetime(seconds: float) -> int:
    return int(float(seconds) * _HUNDRED_NS) + FILETIME_EPOCH


def filetime_to_unix(value: int) -> float:
    if not value:
        return 0.0
    return (int(value) - FILETIME_EPOCH) / _HUNDRED_NS


__all__ = ["FILETIME_EPOCH", "filetime_to_unix", "split_path", "unix_to_filetime"]
