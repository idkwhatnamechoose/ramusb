"""OpenCL backed GPU memory provider.

OpenCL is used through :mod:`ctypes` so ramusb runs on NVIDIA, AMD and Intel
GPUs without extra Python packages.  Only buffer allocation and blocking
host<->device copies are required.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import glob
import sys
from dataclasses import dataclass
from typing import List, Optional

from ..errors import BackendError
from .base import VramAllocator, VramBuffer, VramUnavailable

CL_SUCCESS = 0
CL_DEVICE_TYPE_GPU = 1 << 2

CL_MEM_READ_WRITE = 1 << 0
CL_TRUE = 1

CL_DEVICE_TYPE = 0x1000
CL_DEVICE_MAX_MEM_ALLOC_SIZE = 0x1010
CL_DEVICE_GLOBAL_MEM_SIZE = 0x101F
CL_DEVICE_AVAILABLE = 0x1027
CL_DEVICE_NAME = 0x102B
CL_DEVICE_VENDOR = 0x102C
CL_PLATFORM_NAME = 0x0902

_ERRORS = {
    0: "CL_SUCCESS",
    -1: "CL_DEVICE_NOT_FOUND",
    -2: "CL_DEVICE_NOT_AVAILABLE",
    -3: "CL_COMPILER_NOT_AVAILABLE",
    -4: "CL_MEM_OBJECT_ALLOCATION_FAILURE",
    -5: "CL_OUT_OF_RESOURCES",
    -6: "CL_OUT_OF_HOST_MEMORY",
    -7: "CL_PROFILING_INFO_NOT_AVAILABLE",
    -8: "CL_MEM_COPY_OVERLAP",
    -11: "CL_BUILD_PROGRAM_FAILURE",
    -12: "CL_MAP_FAILURE",
    -30: "CL_INVALID_VALUE",
    -31: "CL_INVALID_DEVICE_TYPE",
    -32: "CL_INVALID_PLATFORM",
    -33: "CL_INVALID_DEVICE",
    -34: "CL_INVALID_CONTEXT",
    -35: "CL_INVALID_QUEUE_PROPERTIES",
    -36: "CL_INVALID_COMMAND_QUEUE",
    -37: "CL_INVALID_HOST_PTR",
    -38: "CL_INVALID_MEM_OBJECT",
    -39: "CL_INVALID_IMAGE_FORMAT_DESCRIPTOR",
    -40: "CL_INVALID_IMAGE_SIZE",
    -41: "CL_INVALID_SAMPLER",
    -44: "CL_INVALID_BINARY",
    -45: "CL_INVALID_BUILD_OPTIONS",
    -46: "CL_INVALID_PROGRAM",
    -47: "CL_INVALID_PROGRAM_EXECUTABLE",
    -48: "CL_INVALID_KERNEL_NAME",
    -49: "CL_INVALID_KERNEL_DEFINITION",
    -50: "CL_INVALID_KERNEL",
    -51: "CL_INVALID_ARG_INDEX",
    -52: "CL_INVALID_ARG_VALUE",
    -53: "CL_INVALID_ARG_SIZE",
    -54: "CL_INVALID_KERNEL_ARGS",
    -55: "CL_INVALID_WORK_DIMENSION",
    -56: "CL_INVALID_WORK_GROUP_SIZE",
    -57: "CL_INVALID_WORK_ITEM_SIZE",
    -58: "CL_INVALID_GLOBAL_OFFSET",
    -59: "CL_INVALID_EVENT_WAIT_LIST",
    -60: "CL_INVALID_EVENT",
    -61: "CL_INVALID_OPERATION",
    -62: "CL_INVALID_GL_OBJECT",
    -63: "CL_INVALID_BUFFER_SIZE",
    -64: "CL_INVALID_MIP_LEVEL",
    -65: "CL_INVALID_GLOBAL_WORK_SIZE",
}


def _error_name(code: int) -> str:
    return _ERRORS.get(code, "OpenCL error %d" % code)


def _candidate_libraries() -> List[str]:
    candidates: List[str] = []
    found = ctypes.util.find_library("OpenCL")
    if found:
        candidates.append(found)
    if sys.platform == "win32":
        candidates.extend(["OpenCL.dll", "opencl.dll"])
    else:
        for pattern in (
            "/usr/lib/x86_64-linux-gnu/libOpenCL.so*",
            "/usr/lib/aarch64-linux-gnu/libOpenCL.so*",
            "/usr/local/cuda*/lib64/libOpenCL.so*",
            "/opt/rocm*/lib/libOpenCL.so*",
        ):
            candidates.extend(sorted(glob.glob(pattern)))
        candidates.extend(["libOpenCL.so.1", "libOpenCL.so"])
    seen = set()
    unique = []
    for item in candidates:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


class OpenClLibrary:
    """Thin ctypes wrapper around the OpenCL ICD loader."""

    def __init__(self) -> None:
        errors = []
        lib = None
        for name in _candidate_libraries():
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError as exc:
                errors.append("%s (%s)" % (name, exc))
        if lib is None:
            raise VramUnavailable(
                "библиотека OpenCL (libOpenCL) не найдена"
                + ("; попытки: " + ", ".join(errors[:3]) if errors else "")
            )
        self.lib = lib
        self._bind()

    def _bind(self) -> None:
        lib = self.lib
        lib.clGetPlatformIDs.argtypes = [
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint),
        ]
        lib.clGetPlatformIDs.restype = ctypes.c_int

        lib.clGetPlatformInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lib.clGetPlatformInfo.restype = ctypes.c_int

        lib.clGetDeviceIDs.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulonglong,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint),
        ]
        lib.clGetDeviceIDs.restype = ctypes.c_int

        lib.clGetDeviceInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lib.clGetDeviceInfo.restype = ctypes.c_int

        lib.clCreateContext.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.clCreateContext.restype = ctypes.c_void_p

        lib.clCreateCommandQueue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulonglong,
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.clCreateCommandQueue.restype = ctypes.c_void_p

        lib.clCreateBuffer.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulonglong,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.clCreateBuffer.restype = ctypes.c_void_p

        lib.clEnqueueWriteBuffer.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        lib.clEnqueueWriteBuffer.restype = ctypes.c_int

        lib.clEnqueueReadBuffer.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        lib.clEnqueueReadBuffer.restype = ctypes.c_int

        lib.clFinish.argtypes = [ctypes.c_void_p]
        lib.clFinish.restype = ctypes.c_int

        lib.clReleaseMemObject.argtypes = [ctypes.c_void_p]
        lib.clReleaseMemObject.restype = ctypes.c_int

        lib.clReleaseCommandQueue.argtypes = [ctypes.c_void_p]
        lib.clReleaseCommandQueue.restype = ctypes.c_int

        lib.clReleaseContext.argtypes = [ctypes.c_void_p]
        lib.clReleaseContext.restype = ctypes.c_int

    def check(self, code: int, action: str) -> None:
        if code != CL_SUCCESS:
            raise BackendError("%s: %s" % (action, _error_name(code)))

    def platform_ids(self) -> List[int]:
        count = ctypes.c_uint(0)
        self.check(
            self.lib.clGetPlatformIDs(0, None, ctypes.byref(count)),
            "clGetPlatformIDs",
        )
        if count.value == 0:
            return []
        platforms = (ctypes.c_void_p * count.value)()
        self.check(
            self.lib.clGetPlatformIDs(count.value, platforms, None),
            "clGetPlatformIDs",
        )
        return [int(platform) for platform in platforms]

    def device_ids(
        self, platform: int, device_type: int = CL_DEVICE_TYPE_GPU
    ) -> List[int]:
        count = ctypes.c_uint(0)
        code = self.lib.clGetDeviceIDs(
            ctypes.c_void_p(platform),
            ctypes.c_ulonglong(device_type),
            0,
            None,
            ctypes.byref(count),
        )
        if code == -1:  # CL_DEVICE_NOT_FOUND
            return []
        self.check(code, "clGetDeviceIDs")
        if count.value == 0:
            return []
        devices = (ctypes.c_void_p * count.value)()
        self.check(
            self.lib.clGetDeviceIDs(
                ctypes.c_void_p(platform),
                ctypes.c_ulonglong(device_type),
                count.value,
                devices,
                None,
            ),
            "clGetDeviceIDs",
        )
        return [int(device) for device in devices]

    def device_string(self, device: int, param: int) -> str:
        size = ctypes.c_size_t(0)
        self.check(
            self.lib.clGetDeviceInfo(
                ctypes.c_void_p(device), param, 0, None, ctypes.byref(size)
            ),
            "clGetDeviceInfo(size)",
        )
        if size.value == 0:
            return ""
        buffer = ctypes.create_string_buffer(size.value)
        self.check(
            self.lib.clGetDeviceInfo(
                ctypes.c_void_p(device), param, size.value, buffer, None
            ),
            "clGetDeviceInfo",
        )
        return buffer.value.decode("utf-8", "replace")

    def device_uint(self, device: int, param: int) -> int:
        value = ctypes.c_uint(0)
        self.check(
            self.lib.clGetDeviceInfo(
                ctypes.c_void_p(device),
                param,
                ctypes.sizeof(value),
                ctypes.byref(value),
                None,
            ),
            "clGetDeviceInfo(uint)",
        )
        return int(value.value)

    def device_size(self, device: int, param: int) -> int:
        value = ctypes.c_size_t(0)
        self.check(
            self.lib.clGetDeviceInfo(
                ctypes.c_void_p(device),
                param,
                ctypes.sizeof(value),
                ctypes.byref(value),
                None,
            ),
            "clGetDeviceInfo(size_t)",
        )
        return int(value.value)

    def platform_name(self, platform: int) -> str:
        size = ctypes.c_size_t(0)
        code = self.lib.clGetPlatformInfo(
            ctypes.c_void_p(platform), CL_PLATFORM_NAME, 0, None, ctypes.byref(size)
        )
        if code != CL_SUCCESS or size.value == 0:
            return ""
        buffer = ctypes.create_string_buffer(size.value)
        code = self.lib.clGetPlatformInfo(
            ctypes.c_void_p(platform), CL_PLATFORM_NAME, size.value, buffer, None
        )
        if code != CL_SUCCESS:
            return ""
        return buffer.value.decode("utf-8", "replace")


@dataclass
class OpenClDeviceInfo:
    index: int
    platform_index: int
    device_index: int
    platform: int
    device: int
    name: str
    vendor: str
    platform_name: str
    global_mem: int
    max_alloc: int


def _enumerate(lib: OpenClLibrary) -> List[OpenClDeviceInfo]:
    infos: List[OpenClDeviceInfo] = []
    for platform_index, platform in enumerate(lib.platform_ids()):
        platform_name = lib.platform_name(platform)
        for device_index, device in enumerate(lib.device_ids(platform)):
            try:
                available = lib.device_uint(device, CL_DEVICE_AVAILABLE)
            except BackendError:  # pragma: no cover
                available = 1
            if not available:
                continue
            try:
                name = lib.device_string(device, CL_DEVICE_NAME)
                vendor = lib.device_string(device, CL_DEVICE_VENDOR)
                global_mem = lib.device_size(device, CL_DEVICE_GLOBAL_MEM_SIZE)
                max_alloc = lib.device_size(device, CL_DEVICE_MAX_MEM_ALLOC_SIZE)
            except BackendError:  # pragma: no cover - flaky drivers
                continue
            infos.append(
                OpenClDeviceInfo(
                    index=len(infos),
                    platform_index=platform_index,
                    device_index=device_index,
                    platform=platform,
                    device=device,
                    name=name or "OpenCL GPU",
                    vendor=vendor,
                    platform_name=platform_name,
                    global_mem=global_mem,
                    max_alloc=max_alloc,
                )
            )
    return infos


def list_devices() -> List[OpenClDeviceInfo]:
    """Enumerate GPUs visible to OpenCL."""
    return _enumerate(OpenClLibrary())


class OpenClBuffer(VramBuffer):
    def __init__(self, allocator: "OpenClAllocator", handle: int, size: int) -> None:
        self._allocator = allocator
        self._handle = handle
        self._size = size
        self._closed = False

    @property
    def size(self) -> int:
        return self._size

    def _check(self) -> None:
        if self._closed:
            raise BackendError("буфер OpenCL уже освобождён")

    def read(self, length: int, offset: int = 0) -> bytes:
        self._check()
        if offset < 0 or length < 0 or offset + length > self._size:
            raise BackendError("чтение за границами буфера OpenCL")
        if length == 0:
            return b""
        host = ctypes.create_string_buffer(length)
        lib = self._allocator.lib.lib
        code = lib.clEnqueueReadBuffer(
            ctypes.c_void_p(self._allocator.queue),
            ctypes.c_void_p(self._handle),
            ctypes.c_uint(CL_TRUE),
            ctypes.c_size_t(offset),
            ctypes.c_size_t(length),
            host,
            ctypes.c_uint(0),
            None,
            None,
        )
        self._allocator.lib.check(code, "clEnqueueReadBuffer")
        return host.raw[:length]

    def write(self, data: bytes, offset: int = 0) -> None:
        self._check()
        if not data:
            return
        if offset < 0 or offset + len(data) > self._size:
            raise BackendError("запись за границами буфера OpenCL")
        host = ctypes.create_string_buffer(bytes(data), len(data))
        lib = self._allocator.lib.lib
        code = lib.clEnqueueWriteBuffer(
            ctypes.c_void_p(self._allocator.queue),
            ctypes.c_void_p(self._handle),
            ctypes.c_uint(CL_TRUE),
            ctypes.c_size_t(offset),
            ctypes.c_size_t(len(data)),
            host,
            ctypes.c_uint(0),
            None,
            None,
        )
        self._allocator.lib.check(code, "clEnqueueWriteBuffer")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        code = self._allocator.lib.lib.clReleaseMemObject(ctypes.c_void_p(self._handle))
        if code != CL_SUCCESS:  # pragma: no cover - shutdown best effort
            raise BackendError("clReleaseMemObject: %s" % _error_name(code))


class OpenClAllocator(VramAllocator):
    provider = "opencl"

    def __init__(self, device_index: int = 0) -> None:
        self.lib = OpenClLibrary()
        devices = _enumerate(self.lib)
        if not devices:
            raise VramUnavailable("OpenCL не видит ни одной видеокарты (GPU)")
        if not 0 <= device_index < len(devices):
            raise VramUnavailable(
                "устройство OpenCL %d не найдено (доступно: %d)"
                % (device_index, len(devices))
            )
        self.info = devices[device_index]
        self.device_name = self.info.name
        self.device_index = device_index

        error = ctypes.c_int(0)
        device_array = (ctypes.c_void_p * 1)(ctypes.c_void_p(self.info.device))
        self.context = self.lib.lib.clCreateContext(
            None, 1, device_array, None, None, ctypes.byref(error)
        )
        if not self.context or error.value != CL_SUCCESS:
            raise BackendError("clCreateContext: %s" % _error_name(error.value))

        error = ctypes.c_int(0)
        self.queue = self.lib.lib.clCreateCommandQueue(
            ctypes.c_void_p(self.context),
            ctypes.c_void_p(self.info.device),
            0,
            ctypes.byref(error),
        )
        if not self.queue or error.value != CL_SUCCESS:
            self.lib.lib.clReleaseContext(ctypes.c_void_p(self.context))
            raise BackendError("clCreateCommandQueue: %s" % _error_name(error.value))

        self._closed = False

    @property
    def total_bytes(self) -> int:
        return self.info.global_mem

    @property
    def free_bytes(self) -> Optional[int]:
        # The portable OpenCL API has no free-memory query; only vendor
        # extensions provide it, so callers must treat this as unknown.
        return None

    @property
    def max_alloc_bytes(self) -> int:
        return self.info.max_alloc or self.info.global_mem

    def allocate(self, size: int) -> VramBuffer:
        if self._closed:
            raise BackendError("OpenCL-контекст уже закрыт")
        if size <= 0:
            raise BackendError("размер OpenCL-буфера должен быть больше нуля")
        error = ctypes.c_int(0)
        handle = self.lib.lib.clCreateBuffer(
            ctypes.c_void_p(self.context),
            ctypes.c_ulonglong(CL_MEM_READ_WRITE),
            ctypes.c_size_t(size),
            None,
            ctypes.byref(error),
        )
        if not handle or error.value != CL_SUCCESS:
            raise BackendError(
                "clCreateBuffer(%d): %s" % (size, _error_name(error.value))
            )
        return OpenClBuffer(self, handle, size)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        lib = self.lib.lib
        lib.clFinish(ctypes.c_void_p(self.queue))
        lib.clReleaseCommandQueue(ctypes.c_void_p(self.queue))
        lib.clReleaseContext(ctypes.c_void_p(self.context))


def open_allocator(device_index: int = 0) -> VramAllocator:
    return OpenClAllocator(device_index)
