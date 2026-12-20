"""Detect how much RAM and VRAM is available for a ramusb volume."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from .errors import BackendError
from .sizing import MiB, format_size

Runner = Callable[[Sequence[str], float], Optional[str]]


@dataclass
class Pool:
    """One memory pool (system RAM or a single GPU)."""

    kind: str  # "ram" or "vram"
    index: int
    name: str
    total: Optional[int]
    available: Optional[int]
    source: str
    locator: Dict[str, object] = field(default_factory=dict)

    @property
    def title(self) -> str:
        if self.kind == "ram":
            return "RAM"
        return "GPU %d: %s" % (self.index, self.name)

    def available_bytes(self) -> int:
        if self.available is not None:
            return self.available
        if self.total is not None:
            return self.total
        return 0


# --------------------------------------------------------------------- helpers
def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _read_int(path: str) -> Optional[int]:
    text = _read_text(path)
    if text is None:
        return None
    text = text.strip()
    if not text or text == "max":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _nvidia_smi_path() -> Optional[str]:
    found = shutil.which("nvidia-smi")
    if found:
        return found
    if sys.platform == "win32":
        candidates = [
            os.path.join(
                os.environ.get("ProgramFiles", r"C:\Program Files"),
                "NVIDIA Corporation",
                "NVSMI",
                "nvidia-smi.exe",
            ),
            os.path.join(
                os.environ.get("SystemRoot", r"C:\Windows"),
                "System32",
                "nvidia-smi.exe",
            ),
        ]
        for candidate in candidates:
            if os.path.isfile(candidate):
                return candidate
    return None


def default_runner(command: Sequence[str], timeout: float = 5.0) -> Optional[str]:
    """Run a diagnostic command and return stdout, or ``None`` if unavailable."""
    if not command:
        return None
    executable = command[0]
    if executable.lower() in ("nvidia-smi", "nvidia-smi.exe"):
        executable = _nvidia_smi_path() or executable
    if shutil.which(executable) is None and not os.path.isfile(executable):
        return None
    run_command = [executable] + list(command[1:])
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            run_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", "replace")


# ------------------------------------------------------------------------- RAM
def parse_meminfo(text: str) -> Dict[str, int]:
    """Parse ``/proc/meminfo`` into a mapping of byte counts."""
    values: Dict[str, int] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, rest = line.partition(":")
        parts = rest.split()
        if not parts:
            continue
        try:
            amount = int(parts[0])
        except ValueError:
            continue
        if len(parts) > 1 and parts[1].lower() == "kb":
            amount *= 1024
        values[key.strip()] = amount
    return values


def _cgroup_v2_relative_path(proc_cgroup: str) -> Optional[str]:
    for line in proc_cgroup.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[1] == "":
            return parts[2].strip() or "/"
    return None


def _cgroup_v1_memory_path(proc_cgroup: str) -> Optional[str]:
    for line in proc_cgroup.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and "memory" in parts[1].split(","):
            return parts[2].strip() or "/"
    return None


def cgroup_memory_limits(
    root: str = "/sys/fs/cgroup",
    proc_cgroup: Optional[str] = None,
) -> tuple:
    """Return ``(limit, usage)`` for the current cgroup, when it is limited."""
    if proc_cgroup is None:
        proc_cgroup = _read_text("/proc/self/cgroup") or ""

    relative = _cgroup_v2_relative_path(proc_cgroup)
    if relative is not None:
        directory = os.path.join(root, relative.lstrip("/"))
        limit = _read_int(os.path.join(directory, "memory.max"))
        usage = _read_int(os.path.join(directory, "memory.current"))
        return limit, usage

    relative = _cgroup_v1_memory_path(proc_cgroup)
    if relative is not None:
        directory = os.path.join(root, "memory", relative.lstrip("/"))
        limit = _read_int(os.path.join(directory, "memory.limit_in_bytes"))
        usage = _read_int(os.path.join(directory, "memory.usage_in_bytes"))
        if limit is not None and limit >= (1 << 60):  # "unlimited" marker
            limit = None
        return limit, usage
    return None, None


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _windows_ram() -> Optional[Pool]:
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    total = int(status.ullTotalPhys)
    available = int(status.ullAvailPhys)
    if total <= 0 and available <= 0:
        return None
    return Pool(
        kind="ram",
        index=0,
        name="RAM",
        total=total or None,
        available=available or None,
        source="GlobalMemoryStatusEx",
    )


def detect_ram(
    meminfo_path: Optional[str] = None,
    cgroup_root: str = "/sys/fs/cgroup",
    proc_cgroup_path: str = "/proc/self/cgroup",
) -> Optional[Pool]:
    """Detect usable system RAM (honouring cgroup limits in containers)."""
    if meminfo_path is None:
        if sys.platform == "win32":
            return _windows_ram()
        meminfo_path = "/proc/meminfo"
    text = _read_text(meminfo_path)
    if text is None:
        return None
    info = parse_meminfo(text)
    total = info.get("MemTotal")
    available: Optional[int]
    if "MemAvailable" in info:
        available = info["MemAvailable"]
    elif "MemFree" in info:
        available = info["MemFree"] + info.get("Buffers", 0) + info.get("Cached", 0)
    else:
        available = None

    proc_cgroup = _read_text(proc_cgroup_path)
    if proc_cgroup:
        limit, usage = cgroup_memory_limits(cgroup_root, proc_cgroup)
        if limit:
            if total is not None:
                total = min(total, limit)
            if usage is not None:
                cg_available = max(0, limit - usage)
                available = (
                    cg_available if available is None else min(available, cg_available)
                )

    if total is None and available is None:
        return None
    return Pool(
        kind="ram",
        index=0,
        name="RAM",
        total=total,
        available=available,
        source=meminfo_path,
    )


# ------------------------------------------------------------------------ VRAM
def parse_nvidia_smi(text: str) -> List[Dict[str, object]]:
    """Parse ``nvidia-smi --query-gpu=index,name,memory.total,memory.free``."""
    devices: List[Dict[str, object]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            index = int(parts[0])
            total = int(float(parts[-2]))
            free = int(float(parts[-1]))
        except ValueError:
            continue
        name = ",".join(parts[1:-2]).strip() or ("GPU %d" % index)
        devices.append(
            {
                "index": index,
                "name": name,
                "total": total * MiB,
                "available": free * MiB,
            }
        )
    return devices


def parse_rocm_smi(text: str) -> List[Dict[str, object]]:
    """Parse ``rocm-smi --showmeminfo vram --json`` output."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []

    cards = []
    for card, info in data.items():
        if not isinstance(info, dict) or not str(card).lower().startswith("card"):
            continue
        suffix = "".join(ch for ch in str(card) if ch.isdigit())
        index = int(suffix) if suffix else len(cards)
        total = used = None
        for key, value in info.items():
            normalized = str(key).lower().replace(" ", "")
            try:
                number = int(float(value))
            except (TypeError, ValueError):
                continue
            if "vram" in normalized and "totalmemory" in normalized:
                total = number
            elif "vram" in normalized and "usedmemory" in normalized:
                used = number
        if total is None:
            continue
        cards.append(
            (
                index,
                {
                    "index": index,
                    "name": "AMD GPU %d" % index,
                    "total": total,
                    "available": max(0, total - used) if used is not None else None,
                },
            )
        )
    cards.sort(key=lambda item: item[0])
    return [card for _, card in cards]


def _vram_from_nvidia_smi(runner: Runner) -> List[Pool]:
    output = runner(
        [
            "nvidia-smi",
            "--query-gpu=index,name,memory.total,memory.free",
            "--format=csv,noheader,nounits",
        ],
        5.0,
    )
    if not output:
        return []
    return [
        Pool(
            kind="vram",
            index=int(device["index"]),
            name=str(device["name"]),
            total=device["total"],
            available=device["available"],
            source="nvidia-smi",
            locator={"vendor": "nvidia", "device_index": int(device["index"])},
        )
        for device in parse_nvidia_smi(output)
    ]


def _vram_from_rocm_smi(runner: Runner) -> List[Pool]:
    output = runner(["rocm-smi", "--showmeminfo", "vram", "--json"], 8.0)
    if not output:
        return []
    return [
        Pool(
            kind="vram",
            index=int(device["index"]),
            name=str(device["name"]),
            total=device["total"],
            available=device["available"],
            source="rocm-smi",
            locator={"vendor": "amd", "device_index": int(device["index"])},
        )
        for device in parse_rocm_smi(output)
    ]


def _vram_from_cuda(runner: Runner) -> List[Pool]:
    try:
        from .vram import cuda

        devices = cuda.list_devices()
    except Exception:
        return []
    return [
        Pool(
            kind="vram",
            index=index,
            name=str(device["name"]),
            total=device["total"],
            available=device["free"],
            source="cuda",
            locator={"vendor": "nvidia", "device_index": index},
        )
        for index, device in enumerate(devices)
    ]


def _vram_from_opencl(runner: Runner) -> List[Pool]:
    try:
        from .vram import opencl

        devices = opencl.list_devices()
    except Exception:
        return []
    return [
        Pool(
            kind="vram",
            index=device.index,
            name=device.name,
            total=device.global_mem,
            available=None,
            source="opencl",
            locator={
                "vendor": device.vendor,
                "device_index": device.index,
                "platform_index": device.platform_index,
            },
        )
        for device in devices
    ]


def detect_vram(runner: Optional[Runner] = None) -> List[Pool]:
    """Detect GPUs and their memory, preferring the most accurate tool."""
    runner = runner or default_runner
    for detector in (
        _vram_from_nvidia_smi,
        _vram_from_rocm_smi,
        _vram_from_cuda,
        _vram_from_opencl,
    ):
        pools = detector(runner)
        if pools:
            return pools
    return []


def detect_all(runner: Optional[Runner] = None) -> List[Pool]:
    pools: List[Pool] = []
    ram = detect_ram()
    if ram is not None:
        pools.append(ram)
    pools.extend(detect_vram(runner))
    return pools


def describe_available(pool: Pool) -> str:
    """Human readable description used by the CLI and the wizard."""
    if pool.available is None:
        return "свободно ? (всего %s)" % format_size(pool.total)
    return "доступно %s (всего %s)" % (
        format_size(pool.available),
        format_size(pool.total) if pool.total is not None else "?",
    )


def find_pool(pools: Sequence[Pool], kind: str, index: int = 0) -> Pool:
    matching = [pool for pool in pools if pool.kind == kind]
    if not matching:
        raise BackendError("память типа %s не найдена" % kind)
    for pool in matching:
        if pool.index == index:
            return pool
    if kind == "vram":
        raise BackendError(
            "GPU %d не найдена (обнаружено GPU: %s)"
            % (index, ", ".join(str(pool.index) for pool in matching))
        )
    return matching[0]
