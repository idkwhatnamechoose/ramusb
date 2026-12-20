"""Native kernel backends (currently tmpfs)."""

from .tmpfs import autodetect_backend, describe_backend, mount_tmpfs

__all__ = ["autodetect_backend", "describe_backend", "mount_tmpfs"]
