import os
import sys

import pytest

from ramusb.mounts import find_mount, is_mounted, mount_entries, ramusb_mounts

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="Linux mount table tests"
)


def test_mount_entries_contains_root():
    entries = mount_entries()
    assert entries
    root = [entry for entry in entries if entry.target == "/"]
    assert root
    assert root[0].fstype


def test_is_mounted_root_and_missing(tmp_path):
    assert is_mounted("/")
    assert not is_mounted(tmp_path / "missing")
    assert find_mount("/") is not None
    assert find_mount(tmp_path / "missing") is None


def test_is_mounted_does_not_stat(tmp_path):
    # A nonexistent path must not raise and must not require the path to exist.
    assert is_mounted(str(tmp_path / "deep" / "nope")) is False


def test_ramusb_mounts_returns_list():
    mounts = ramusb_mounts()
    assert isinstance(mounts, list)
    for mount in mounts:
        assert mount.kind in ("ram", "vram")
        assert mount.backend
        assert os.path.isabs(mount.path)


def test_mount_state_roundtrip(tmp_path, monkeypatch):
    from ramusb.mounts import load_mount_states, remove_mount_state, save_mount_state

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    save_mount_state("/", kind="ram", backend="fuse", size=12345)
    states = load_mount_states()
    assert states["/"]["size"] == 12345
    assert states["/"]["kind"] == "ram"
    remove_mount_state("/")
    assert "/" not in load_mount_states()


def test_stale_state_is_pruned(tmp_path, monkeypatch):
    from ramusb.mounts import load_mount_states, save_mount_state

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    save_mount_state(str(tmp_path / "not-mounted"), kind="ram", size=1)
    assert load_mount_states() == {}
    state_files = list((tmp_path / "ramusb").glob("*.json"))
    assert state_files == []
