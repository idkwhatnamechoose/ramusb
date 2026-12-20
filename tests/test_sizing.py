import pytest

from ramusb.errors import SizeError
from ramusb.sizing import (
    GiB,
    KiB,
    MiB,
    compute_reserve,
    default_size,
    format_size,
    parse_size,
    plan_size,
    round_down,
    round_up,
)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("0", 0),
        ("1024", 1024),
        ("1K", KiB),
        ("1KB", 1000),
        ("1KiB", KiB),
        ("2M", 2 * MiB),
        ("1.5G", int(1.5 * GiB)),
        ("1,5 GiB", int(1.5 * GiB)),
        ("  512 mib  ", 512 * MiB),
        ("2T", 2 * 1024**4),
        ("100B", 100),
    ],
)
def test_parse_size(text, expected):
    assert parse_size(text) == expected


def test_parse_percent():
    assert parse_size("50%", base=1000) == 500
    assert parse_size("100%", base=123) == 123
    with pytest.raises(SizeError):
        parse_size("50%")
    with pytest.raises(SizeError):
        parse_size("0%", base=100)
    with pytest.raises(SizeError):
        parse_size("101%", base=100)


@pytest.mark.parametrize("bad", ["", "abc", "12X", "-5M", "1.2.3G", "M"])
def test_parse_size_invalid(bad):
    with pytest.raises(SizeError):
        parse_size(bad)


def test_format_size():
    assert format_size(0) == "0 B"
    assert format_size(512) == "512 B"
    assert format_size(KiB) == "1.00 KiB"
    assert format_size(1536 * MiB) == "1.50 GiB"
    assert format_size(None) == "?"
    assert format_size(10 * GiB, precise=False) == "10 GiB"


def test_rounding():
    assert round_down(1000, 64) == 960
    assert round_up(1000, 64) == 1024
    assert round_down(100, 64) == 64
    assert round_up(0, 64) == 0


def test_plan_size_ok():
    plan = plan_size("2G", available=8 * GiB, reserve=512 * MiB, block_size=64 * KiB)
    assert plan.size == 2 * GiB
    assert plan.selectable == 8 * GiB - 512 * MiB
    assert plan.requested == 2 * GiB


def test_plan_size_percent_of_selectable():
    plan = plan_size("50%", available=8 * GiB, reserve=1 * GiB, block_size=64 * KiB)
    assert plan.size == round_down((7 * GiB) // 2, 64 * KiB)


def test_plan_size_rejects_too_large():
    with pytest.raises(SizeError) as error:
        plan_size("8G", available=8 * GiB, reserve=512 * MiB, block_size=64 * KiB)
    assert "доступно" in str(error.value)


def test_plan_size_aligns_down():
    plan = plan_size("1000", available=10_000, reserve=0, block_size=512)
    assert plan.size == 512


def test_plan_size_minimum():
    with pytest.raises(SizeError):
        plan_size("1", available=10_000, reserve=0, block_size=4096, minimum=4096)


def test_plan_size_no_room():
    with pytest.raises(SizeError):
        plan_size("1M", available=256 * MiB, reserve=256 * MiB, block_size=4096)


def test_compute_reserve():
    assert compute_reserve("ram", 4 * GiB, 4 * GiB) == max(
        512 * MiB, int(4 * GiB * 0.08)
    )
    assert compute_reserve("vram", 8 * GiB, 8 * GiB) == max(
        256 * MiB, int(8 * GiB * 0.05)
    )
    # reserve never consumes everything
    assert compute_reserve("ram", 600 * MiB, 600 * MiB) <= 600 * MiB - 16 * MiB
    assert compute_reserve("ram", 100 * MiB, 100 * MiB) == 84 * MiB


def test_default_size():
    assert default_size(8 * GiB, 512 * MiB, 64 * KiB) == round_down(
        (8 * GiB - 512 * MiB) // 2, 64 * KiB
    )
    assert default_size(0, 0, 64 * KiB) == 0
