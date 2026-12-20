import sys

from ramusb.detect import Pool
from ramusb.tui import run_wizard

BACKEND = "winfsp" if sys.platform == "win32" else "fuse"


def _inputs(values):
    iterator = iter(values)

    def fake_input(prompt):
        try:
            return next(iterator)
        except StopIteration:
            raise EOFError()

    return fake_input


def test_wizard_ram(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "ramusb.tui.detect_all",
        lambda: [Pool("ram", 0, "RAM", 2 * 1024**3, 2 * 1024**3, "test")],
    )
    output = []
    path = str(tmp_path / "disk")
    spec = run_wizard(
        input_fn=_inputs(["1", "256M", path, BACKEND, "y"]),
        output_fn=output.append,
    )
    assert spec is not None
    assert spec.kind == "ram"
    assert spec.size == 256 * 1024**2
    assert spec.mountpoint == path
    assert spec.backend == BACKEND
    assert any("Доступная память" in line for line in output)


def test_wizard_retries_invalid_size(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "ramusb.tui.detect_all",
        lambda: [Pool("ram", 0, "RAM", 1024**3, 1024**3, "test")],
    )
    output = []
    path = str(tmp_path / "disk")
    spec = run_wizard(
        input_fn=_inputs(["1", "999G", "64M", path, "auto", "y"]),
        output_fn=output.append,
    )
    assert spec is not None
    assert spec.size == 64 * 1024**2
    assert any("Ошибка" in line for line in output)


def test_wizard_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "ramusb.tui.detect_all",
        lambda: [Pool("ram", 0, "RAM", 1024**3, 1024**3, "test")],
    )
    spec = run_wizard(
        input_fn=_inputs(["1", "64M", str(tmp_path / "d"), BACKEND, "n"]),
        output_fn=lambda line: None,
    )
    assert spec is None


def test_wizard_vram(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "ramusb.tui.detect_all",
        lambda: [
            Pool("ram", 0, "RAM", 1024**3, 1024**3, "test"),
            Pool("vram", 0, "GPU", 8 * 1024**3, 8 * 1024**3, "test"),
        ],
    )
    path = str(tmp_path / "vram")
    spec = run_wizard(
        input_fn=_inputs(["2", "1G", path, "y"]),
        output_fn=lambda line: None,
    )
    assert spec is not None
    assert spec.kind == "vram"
    assert spec.mountpoint == path
    assert spec.size == 1024**3


def test_wizard_invalid_choice(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "ramusb.tui.detect_all",
        lambda: [Pool("ram", 0, "RAM", 1024**3, 1024**3, "test")],
    )
    output = []
    spec = run_wizard(
        input_fn=_inputs(["9", "1", "32M", str(tmp_path / "d"), BACKEND, "y"]),
        output_fn=output.append,
    )
    assert spec is not None
    assert any("Введите номер" in line for line in output)
