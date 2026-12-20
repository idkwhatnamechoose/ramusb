"""CUDA (libcudart) backed GPU memory provider.

The CUDA runtime API is small enough to be used through :mod:`ctypes`, which
keeps ramusb free of third-party Python dependencies.  Only four entry points
are needed: device enumeration, allocation/free and host<->device copies.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import glob
import os
import sys
from typing import List, Optional

from ..errors import BackendError
from .base import VramAllocator, VramBuffer, VramUnavailable

_cudaErrorMemoryAllocation = 2
_cudaMemcpyHostToDevice = 1
_cudaMemcpyDeviceToHost = 2


def _candidate_libraries() -> List[str]:
    candidates: List[str] = []
    found = ctypes.util.find_library("cudart")
    if found:
        candidates.append(found)
    if sys.platform == "win32":
        roots = []
        for env_name in ("CUDA_PATH", "CUDA_HOME"):
            value = os.environ.get(env_name)
            if value:
                roots.append(os.path.join(value, "bin"))
        roots.append(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA")
        for root in roots:
            if root.lower().endswith("\\cuda"):
                candidates.extend(
                    sorted(glob.glob(os.path.join(root, "v*", "bin", "cudart64_*.dll")))
                )
            else:
                candidates.extend(
                    sorted(glob.glob(os.path.join(root, "cudart64_*.dll")))
                )
        candidates.extend(
            [
                "cudart64_12.dll",
                "cudart64_11.dll",
                "cudart64_110.dll",
                "cudart64_102.dll",
                "cudart64_101.dll",
                "cudart64_100.dll",
            ]
        )
    else:
        for pattern in (
            "/usr/local/cuda*/lib64/libcudart.so*",
            "/usr/local/cuda*/lib/libcudart.so*",
            "/usr/lib/x86_64-linux-gnu/libcudart.so*",
            "/usr/lib/aarch64-linux-gnu/libcudart.so*",
        ):
            candidates.extend(sorted(glob.glob(pattern)))
        candidates.extend(
            [
                "libcudart.so",
                "libcudart.so.12",
                "libcudart.so.11.0",
                "libcudart.so.11",
            ]
        )
    # Prefer plain versioned names, avoid duplicates while keeping order.
    seen = set()
    unique = []
    for item in candidates:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _load_library() -> ctypes.CDLL:
    errors = []
    for name in _candidate_libraries():
        try:
            lib = ctypes.CDLL(name)
        except OSError as exc:
            errors.append("%s (%s)" % (name, exc))
            continue
        return _bind(lib)
    raise VramUnavailable(
        "библиотека CUDA runtime (libcudart) не найдена"
        + ("; попытки: " + ", ".join(errors[:3]) if errors else "")
    )


def _bind(lib: ctypes.CDLL) -> ctypes.CDLL:
    lib.cudaGetDeviceCount.argtypes = [ctypes.POINTER(ctypes.c_int)]
    lib.cudaGetDeviceCount.restype = ctypes.c_int

    lib.cudaSetDevice.argtypes = [ctypes.c_int]
    lib.cudaSetDevice.restype = ctypes.c_int

    lib.cudaGetDeviceProperties.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.cudaGetDeviceProperties.restype = ctypes.c_int

    lib.cudaMemGetInfo.argtypes = [
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.cudaMemGetInfo.restype = ctypes.c_int

    lib.cudaMalloc.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_size_t]
    lib.cudaMalloc.restype = ctypes.c_int

    lib.cudaFree.argtypes = [ctypes.c_void_p]
    lib.cudaFree.restype = ctypes.c_int

    lib.cudaMemcpy.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_int,
    ]
    lib.cudaMemcpy.restype = ctypes.c_int

    lib.cudaGetErrorString.argtypes = [ctypes.c_int]
    lib.cudaGetErrorString.restype = ctypes.c_char_p

    lib.cudaGetLastError.restype = ctypes.c_int
    return lib


class _CudaRuntime:
    def __init__(self) -> None:
        self.lib = _load_library()

    def error_string(self, code: int) -> str:
        try:
            raw = self.lib.cudaGetErrorString(code)
            if raw:
                return raw.decode("utf-8", "replace")
        except Exception:  # pragma: no cover - defensive
            pass
        return "cuda error %d" % code

    def check(self, code: int, action: str) -> None:
        if code != 0:
            raise BackendError("%s: %s (%d)" % (action, self.error_string(code), code))

    def device_count(self) -> int:
        count = ctypes.c_int(0)
        self.check(
            self.lib.cudaGetDeviceCount(ctypes.byref(count)), "cudaGetDeviceCount"
        )
        return count.value

    def device_name(self, index: int) -> str:
        buffer = ctypes.create_string_buffer(4096)
        code = self.lib.cudaGetDeviceProperties(buffer, index)
        if code != 0:
            return "CUDA device %d" % index
        name = buffer.raw.split(b"\0", 1)[0]
        return name.decode("utf-8", "replace") or "CUDA device %d" % index

    def mem_info(self, index: int) -> tuple:
        self.check(self.lib.cudaSetDevice(index), "cudaSetDevice")
        free = ctypes.c_size_t(0)
        total = ctypes.c_size_t(0)
        self.check(
            self.lib.cudaMemGetInfo(ctypes.byref(free), ctypes.byref(total)),
            "cudaMemGetInfo",
        )
        return total.value, free.value


class CudaBuffer(VramBuffer):
    def __init__(self, runtime: _CudaRuntime, pointer: int, size: int) -> None:
        self._runtime = runtime
        self._pointer = pointer
        self._size = size
        self._closed = False

    @property
    def size(self) -> int:
        return self._size

    def _check(self) -> None:
        if self._closed:
            raise BackendError("буфер CUDA уже освобождён")

    def read(self, length: int, offset: int = 0) -> bytes:
        self._check()
        if offset < 0 or length < 0 or offset + length > self._size:
            raise BackendError("чтение за границами буфера CUDA")
        if length == 0:
            return b""
        host = ctypes.create_string_buffer(length)
        code = self._runtime.lib.cudaMemcpy(
            ctypes.c_void_p(ctypes.addressof(host)),
            ctypes.c_void_p(self._pointer + offset),
            ctypes.c_size_t(length),
            _cudaMemcpyDeviceToHost,
        )
        self._runtime.check(code, "cudaMemcpy(device->host)")
        return host.raw[:length]

    def write(self, data: bytes, offset: int = 0) -> None:
        self._check()
        if not data:
            return
        if offset < 0 or offset + len(data) > self._size:
            raise BackendError("запись за границами буфера CUDA")
        host = ctypes.create_string_buffer(bytes(data), len(data))
        code = self._runtime.lib.cudaMemcpy(
            ctypes.c_void_p(self._pointer + offset),
            ctypes.c_void_p(ctypes.addressof(host)),
            ctypes.c_size_t(len(data)),
            _cudaMemcpyHostToDevice,
        )
        self._runtime.check(code, "cudaMemcpy(host->device)")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        code = self._runtime.lib.cudaFree(ctypes.c_void_p(self._pointer))
        if code != 0:  # pragma: no cover - best effort during shutdown
            raise BackendError("cudaFree: %s" % self._runtime.error_string(code))


class CudaAllocator(VramAllocator):
    provider = "cuda"

    def __init__(self, device_index: int = 0) -> None:
        self._runtime = _CudaRuntime()
        count = self._runtime.device_count()
        if count <= 0:
            raise VramUnavailable("CUDA не видит ни одной видеокарты")
        if not 0 <= device_index < count:
            raise VramUnavailable(
                "устройство CUDA %d не найдено (доступно: %d)" % (device_index, count)
            )
        self.device_index = device_index
        self.device_name = self._runtime.device_name(device_index)
        self._total, self._free = self._runtime.mem_info(device_index)
        self._closed = False

    @property
    def total_bytes(self) -> int:
        return self._total

    @property
    def free_bytes(self) -> Optional[int]:
        return self._free

    @property
    def max_alloc_bytes(self) -> int:
        # CUDA can allocate any size that fits into free device memory.
        return self._total

    def allocate(self, size: int) -> VramBuffer:
        if self._closed:
            raise BackendError("CUDA-контекст уже закрыт")
        if size <= 0:
            raise BackendError("размер CUDA-буфера должен быть больше нуля")
        pointer = ctypes.c_void_p(0)
        code = self._runtime.lib.cudaMalloc(
            ctypes.byref(pointer), ctypes.c_size_t(size)
        )
        if code == _cudaErrorMemoryAllocation:
            raise BackendError(
                "в VRAM не хватает памяти для %d байт (свободно %s)"
                % (size, self.free_bytes)
            )
        self._runtime.check(code, "cudaMalloc")
        return CudaBuffer(self._runtime, pointer.value, size)

    def close(self) -> None:
        self._closed = True


def list_devices() -> List[dict]:
    """Return information about CUDA devices (used for diagnostics/tests)."""
    runtime = _CudaRuntime()
    devices = []
    for index in range(runtime.device_count()):
        try:
            total, free = runtime.mem_info(index)
        except BackendError:  # pragma: no cover - unusual driver states
            total, free = None, None
        devices.append(
            {
                "provider": "cuda",
                "index": index,
                "name": runtime.device_name(index),
                "total": total,
                "free": free,
            }
        )
    return devices


def open_allocator(device_index: int = 0) -> VramAllocator:
    return CudaAllocator(device_index)
