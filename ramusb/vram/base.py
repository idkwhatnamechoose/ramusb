"""Provider independent interfaces for allocating GPU memory."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from ..errors import BackendError


class VramUnavailable(BackendError):
    """No usable GPU memory provider was found."""


class VramBuffer(ABC):
    """A device memory allocation that can be read and written from the host."""

    @property
    @abstractmethod
    def size(self) -> int:
        """Allocation size in bytes."""

    @abstractmethod
    def read(self, length: int, offset: int = 0) -> bytes:
        """Copy ``length`` bytes from the device to host memory."""

    @abstractmethod
    def write(self, data: bytes, offset: int = 0) -> None:
        """Copy ``data`` from host memory to the device."""

    @abstractmethod
    def close(self) -> None:
        """Free the allocation."""


class VramAllocator(ABC):
    """A GPU device that can hand out :class:`VramBuffer` allocations."""

    provider: str = "?"
    device_name: str = "?"

    @property
    @abstractmethod
    def total_bytes(self) -> int:
        """Total size of the device's memory."""

    @property
    @abstractmethod
    def free_bytes(self) -> Optional[int]:
        """Free memory reported by the driver, if it can be queried."""

    @property
    @abstractmethod
    def max_alloc_bytes(self) -> int:
        """Largest single allocation supported by the device."""

    @abstractmethod
    def allocate(self, size: int) -> VramBuffer:
        """Allocate ``size`` bytes of device memory."""

    @abstractmethod
    def close(self) -> None:
        """Release the provider context."""

    def __enter__(self) -> "VramAllocator":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def open_allocator(preferred: str = "auto", device_index: int = 0) -> VramAllocator:
    """Open a CUDA or OpenCL allocator.

    ``preferred`` is one of ``auto``, ``cuda`` or ``opencl``.  On NVIDIA systems
    CUDA is preferred because device numbering matches ``nvidia-smi`` and the
    driver reports free memory accurately; OpenCL covers AMD/Intel vendors.
    """
    preferred = (preferred or "auto").lower()
    if preferred not in ("auto", "cuda", "opencl"):
        raise BackendError(
            "неизвестный VRAM-провайдер %r (auto, cuda, opencl)" % preferred
        )

    errors = []
    order = ("cuda", "opencl") if preferred == "auto" else (preferred,)
    for provider in order:
        try:
            if provider == "cuda":
                from .cuda import open_allocator as opener
            else:
                from .opencl import open_allocator as opener
            return opener(device_index)
        except VramUnavailable as exc:
            errors.append("%s: %s" % (provider, exc))
        except BackendError as exc:
            errors.append("%s: %s" % (provider, exc))

    raise VramUnavailable(
        "не удалось открыть память GPU (проверьте драйверы CUDA/OpenCL): "
        + "; ".join(errors)
    )
