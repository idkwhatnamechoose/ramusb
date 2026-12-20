"""WinFsp integration; runs on Windows only when WinFsp is installed."""

import hashlib
import os

import pytest

from ramusb.compat import IS_WINDOWS, default_mountpoint
from ramusb.detect import Pool
from ramusb.mounts import ramusb_mounts
from ramusb.session import open_ram
from ramusb.windows import winfsp_available

pytestmark = pytest.mark.skipif(
    not IS_WINDOWS or not winfsp_available()[0],
    reason="WinFsp is not available on this machine",
)

MiB = 1024 * 1024


def test_winfsp_ram_volume_roundtrip():
    pool = Pool("ram", 0, "RAM", 256 * MiB, 256 * MiB, "test")
    mountpoint = default_mountpoint("ram")
    session = open_ram(pool, 32 * MiB, mountpoint, backend="winfsp")
    root = session.path.rstrip("\\/") + "\\"
    try:
        data = os.urandom(2 * MiB + 123)
        path = os.path.join(root, "data.bin")
        with open(path, "wb") as handle:
            handle.write(data)
        with open(path, "rb") as handle:
            assert (
                hashlib.sha256(handle.read()).digest() == hashlib.sha256(data).digest()
            )
        assert "data.bin" in os.listdir(root)
        os.mkdir(os.path.join(root, "sub"))
        os.rename(path, os.path.join(root, "sub", "renamed.bin"))
        assert os.path.isfile(os.path.join(root, "sub", "renamed.bin"))
        os.unlink(os.path.join(root, "sub", "renamed.bin"))
        os.rmdir(os.path.join(root, "sub"))
        from ramusb.mounts import _pid_alive, load_mount_states

        states = load_mount_states()
        assert _pid_alive(os.getpid()), "own pid should be alive"
        assert session.path in states, (session.path, states)
        mounts = ramusb_mounts()
        assert any(mount.path == session.path for mount in mounts), (
            session.path,
            mounts,
            states,
        )
    finally:
        session.close()
    assert not any(mount.path == session.path for mount in ramusb_mounts())


def test_winfsp_case_insensitive_names():
    pool = Pool("ram", 0, "RAM", 128 * MiB, 128 * MiB, "test")
    session = open_ram(pool, 16 * MiB, default_mountpoint("ram"), backend="winfsp")
    root = session.path.rstrip("\\/") + "\\"
    try:
        with open(os.path.join(root, "MixedCase.txt"), "wb") as handle:
            handle.write(b"case")
        with open(os.path.join(root, "mixedcase.TXT"), "rb") as handle:
            assert handle.read() == b"case"
    finally:
        session.close()
