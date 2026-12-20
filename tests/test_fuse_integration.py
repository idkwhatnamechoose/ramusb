import ctypes
import errno
import os
import signal
import stat
import subprocess
import sys
import threading
import time

import pytest

from ramusb.compat import geteuid
from ramusb.devices.memory import MemoryDevice
from ramusb.fuse.server import FuseServer, fuse_available
from ramusb.mounts import is_mounted, unmount
from ramusb.volume import Volume

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not fuse_available()[0],
    reason="FUSE недоступен в этом окружении",
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENOSPC = errno.ENOSPC


@pytest.fixture
def mount(tmp_path):
    mountpoint = tmp_path / "mnt"
    mountpoint.mkdir()
    volume = Volume(MemoryDevice(16 * 1024 * 1024), uid=os.getuid(), gid=os.getgid())
    server = FuseServer(volume, str(mountpoint), fsname="ramusb-ram", force=True)
    server.start()
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    try:
        yield str(mountpoint), volume
    finally:
        try:
            server.unmount()
        except Exception:
            if is_mounted(str(mountpoint)):
                try:
                    unmount(str(mountpoint), lazy=True)
                except Exception:
                    pass
        thread.join(timeout=10)
        try:
            volume.close()
        except Exception:
            pass


def test_symlinked_mountpoint(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    volume = Volume(MemoryDevice(1024 * 1024), uid=os.getuid(), gid=os.getgid())
    server = FuseServer(volume, str(link), fsname="ramusb-ram", force=True)
    server.start()
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    try:
        assert server.mountpoint == os.path.realpath(real)
        with open(link / "file", "wb") as handle:
            handle.write(b"via symlink")
        with open(real / "file", "rb") as handle:
            assert handle.read() == b"via symlink"
    finally:
        try:
            server.unmount()
        except Exception:
            if is_mounted(str(real)):
                unmount(str(real), lazy=True)
        thread.join(timeout=10)
        volume.close()


def test_basic_file_io(mount):
    mountpoint, _volume = mount
    path = os.path.join(mountpoint, "hello.txt")
    with open(path, "wb") as handle:
        handle.write(b"hello vram/ram")
    with open(path, "rb") as handle:
        assert handle.read() == b"hello vram/ram"
    stat = os.stat(path)
    assert stat.st_size == 14
    assert stat.st_uid == os.getuid()
    fs = os.statvfs(mountpoint)
    assert fs.f_bsize == 65536
    assert fs.f_blocks == 256


def test_large_file_roundtrip(mount):
    mountpoint, _volume = mount
    data = os.urandom(3 * 1024 * 1024 + 12345)
    path = os.path.join(mountpoint, "big.bin")
    with open(path, "wb") as handle:
        handle.write(data)
    with open(path, "rb") as handle:
        assert handle.read() == data


def test_directories_and_rename(mount):
    mountpoint, _volume = mount
    os.mkdir(os.path.join(mountpoint, "dir"))
    os.mkdir(os.path.join(mountpoint, "dir", "sub"))
    with open(os.path.join(mountpoint, "dir", "sub", "x"), "wb") as handle:
        handle.write(b"x" * 100)
    assert os.listdir(os.path.join(mountpoint, "dir")) == ["sub"]
    os.rename(
        os.path.join(mountpoint, "dir", "sub", "x"),
        os.path.join(mountpoint, "dir", "sub", "y"),
    )
    assert os.path.exists(os.path.join(mountpoint, "dir", "sub", "y"))
    os.rename(
        os.path.join(mountpoint, "dir", "sub"), os.path.join(mountpoint, "renamed")
    )
    assert os.path.exists(os.path.join(mountpoint, "renamed", "y"))
    os.unlink(os.path.join(mountpoint, "renamed", "y"))
    os.rmdir(os.path.join(mountpoint, "renamed"))
    os.rmdir(os.path.join(mountpoint, "dir"))
    assert os.listdir(mountpoint) == []


def test_renameat2(mount):
    mountpoint, _volume = mount
    old = os.path.join(mountpoint, "old-name")
    new = os.path.join(mountpoint, "new-name")
    with open(old, "wb") as handle:
        handle.write(b"data")
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    if not hasattr(libc, "renameat2"):
        pytest.skip("renameat2 недоступен")
    libc.renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    at_fdcwd = -100
    assert libc.renameat2(at_fdcwd, old.encode(), at_fdcwd, new.encode(), 0) == 0
    assert os.path.exists(new) and not os.path.exists(old)
    # RENAME_NOREPLACE (1) must fail when the target exists.
    assert libc.renameat2(at_fdcwd, new.encode(), at_fdcwd, old.encode(), 0) == 0
    with open(new, "wb") as handle:
        handle.write(b"occupied")
    ctypes.set_errno(0)
    result = libc.renameat2(at_fdcwd, old.encode(), at_fdcwd, new.encode(), 1)
    assert result == -1
    assert ctypes.get_errno() == errno.EEXIST


def test_append_truncate_chmod(mount):
    mountpoint, _volume = mount
    path = os.path.join(mountpoint, "a")
    with open(path, "wb") as handle:
        handle.write(b"A" * 10)
    with open(path, "ab") as handle:
        handle.write(b"B" * 5)
    with open(path, "rb") as handle:
        assert handle.read() == b"A" * 10 + b"B" * 5
    os.truncate(path, 4)
    with open(path, "rb") as handle:
        assert handle.read() == b"AAAA"
    os.chmod(path, 0o600)
    assert os.stat(path).st_mode & 0o777 == 0o600


def test_fsync_file_and_directory(mount):
    mountpoint, _volume = mount
    path = os.path.join(mountpoint, "fsync-file")
    with open(path, "wb") as handle:
        handle.write(b"sync me")
        handle.flush()
        os.fsync(handle.fileno())
    fd = os.open(mountpoint, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def test_mknod_regular_file(mount):
    mountpoint, _volume = mount
    path = os.path.join(mountpoint, "mknod-file")
    try:
        os.mknod(path, 0o100644)
    except PermissionError:
        pytest.skip("mknod для обычных файлов запрещён в этом окружении")
    assert stat.S_ISREG(os.stat(path).st_mode)
    with open(path, "wb") as handle:
        handle.write(b"created by mknod")
    assert os.path.getsize(path) == 16


def test_sparse_file(mount):
    mountpoint, _volume = mount
    path = os.path.join(mountpoint, "sparse")
    with open(path, "wb") as handle:
        handle.seek(100_000)
        handle.write(b"Z")
    with open(path, "rb") as handle:
        data = handle.read()
    assert len(data) == 100_001
    assert data[:100_000] == b"\0" * 100_000
    assert data[-1:] == b"Z"


def test_enospc(mount):
    mountpoint, _volume = mount
    path = os.path.join(mountpoint, "huge")
    with pytest.raises(OSError) as error:
        with open(path, "wb") as handle:
            handle.write(b"Q" * (17 * 1024 * 1024))
    assert error.value.errno == ENOSPC


def test_rmdir_nonempty(mount):
    mountpoint, _volume = mount
    os.mkdir(os.path.join(mountpoint, "d"))
    with open(os.path.join(mountpoint, "d", "f"), "wb") as handle:
        handle.write(b"x")
    with pytest.raises(OSError) as error:
        os.rmdir(os.path.join(mountpoint, "d"))
    assert error.value.errno == errno.ENOTEMPTY


def test_many_files(mount):
    mountpoint, _volume = mount
    for index in range(120):
        with open(os.path.join(mountpoint, "f%03d" % index), "wb") as handle:
            handle.write(b"x")
    assert len(os.listdir(mountpoint)) == 120


def test_cli_mount_and_sigint(tmp_path):
    mountpoint = tmp_path / "cli-mnt"
    mountpoint.mkdir()
    env = dict(os.environ, PYTHONPATH=REPO_ROOT)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "ramusb",
            "mount",
            "ram",
            "-s",
            "64M",
            "-p",
            str(mountpoint),
            "--backend",
            "fuse",
        ],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 20
        while time.time() < deadline and not is_mounted(str(mountpoint)):
            if process.poll() is not None:
                break
            time.sleep(0.05)
        assert is_mounted(str(mountpoint)), process.communicate(timeout=5)
        # Wait until the FUSE server answers requests (and installed its
        # signal handlers) before interrupting it.
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                os.listdir(mountpoint)
                break
            except OSError:
                time.sleep(0.05)
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=20)
        assert process.returncode == 0, (out, err)
        assert not is_mounted(str(mountpoint))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if is_mounted(str(mountpoint)):
            unmount(str(mountpoint), lazy=True)


@pytest.mark.skipif(
    geteuid() != 0 or os.environ.get("RAMUSB_TEST_TMPFS") != "1",
    reason="tmpfs-тест запускается под root с RAMUSB_TEST_TMPFS=1",
)
def test_tmpfs_backend(tmp_path):
    from ramusb.backends.tmpfs import mount_tmpfs

    target = tmp_path / "tmpfs"
    target.mkdir()
    mount_tmpfs(str(target), 32 * 1024 * 1024)
    try:
        with open(target / "x", "wb") as handle:
            handle.write(b"tmpfs")
        assert (target / "x").read_bytes() == b"tmpfs"
    finally:
        unmount(str(target))
