import json
import os
import sys

import pytest

from ramusb.cli import main


def test_list_json(capsys):
    assert main(["list", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    ram = [item for item in payload if item["kind"] == "ram"]
    assert ram
    assert ram[0]["total"] > 0
    assert ram[0]["available"] > 0
    assert ram[0]["max_selectable"] >= 0


def test_list_human(capsys):
    assert main(["list"]) == 0
    out = capsys.readouterr().out
    assert "RAM" in out
    assert "резерв" in out


def test_status_empty(capsys):
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "ramusb" in out.lower()


def test_status_json(capsys):
    assert main(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)


def test_umount_not_mounted(capsys):
    code = main(["umount", "/definitely/not/mounted"])
    assert code == 3
    assert "Ошибка" in capsys.readouterr().err


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 0)() == 0,
    reason="tmpfs only works as non-root Linux",
)
def test_tmpfs_requires_root(capsys):
    code = main(["mount", "ram", "-s", "1M", "--backend", "tmpfs"])
    assert code == 3
    assert "root" in capsys.readouterr().err


def test_size_too_large(capsys):
    code = main(["mount", "ram", "-s", "9999T"])
    assert code == 2
    assert "доступно" in capsys.readouterr().err


def test_invalid_size(capsys):
    code = main(["mount", "ram", "-s", "12X"])
    assert code == 2
    assert "Ошибка" in capsys.readouterr().err


def test_bad_backend(capsys):
    with pytest.raises(SystemExit):
        main(["mount", "ram", "-s", "1M", "--backend", "nope"])


def test_version(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert "ramusb" in capsys.readouterr().out


def test_doctor(capsys):
    assert main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert ("WinFsp" if sys.platform == "win32" else "FUSE") in out
    assert "RAM" in out
