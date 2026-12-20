import sys

import pytest

from ramusb.compat import is_drive_mount, normalize_mountpoint
from ramusb.windows.paths import filetime_to_unix, split_path, unix_to_filetime


def test_split_path():
    assert split_path("\\") == []
    assert split_path("\\dir\\file") == ["dir", "file"]
    assert split_path("/dir//sub/./file") == ["dir", "sub", "file"]
    assert split_path("\\dir\\..\\file") == ["file"]
    with pytest.raises(ValueError):
        split_path("\\..\\escape")


def test_filetime_roundtrip():
    for seconds in (0, 1_600_000_000, 1_700_000_000.5):
        value = unix_to_filetime(seconds)
        assert abs(filetime_to_unix(value) - seconds) <= 1e-6


def test_drive_letters_detection():
    assert is_drive_mount("R:")
    assert is_drive_mount("c:\\")
    assert not is_drive_mount("C:\\temp")
    assert not is_drive_mount("/mnt/ram")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")
def test_normalize_windows_mountpoint():
    assert normalize_mountpoint("r:") == "R:"
    assert normalize_mountpoint("R:\\") == "R:"
