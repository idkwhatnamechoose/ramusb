"""Size parsing, formatting and validation helpers.

All sizes handled by ramusb are integers in bytes.  User input may look like
``2G``, ``512 MiB``, ``1.5GiB``, ``104857600`` or ``60%`` (of an explicitly
supplied base value).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .errors import SizeError

KiB = 1024
MiB = 1024 * KiB
GiB = 1024 * MiB
TiB = 1024 * GiB
PiB = 1024 * TiB

_SIZE_RE = re.compile(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-z%]*)\s*$")

# Bare letters are interpreted as binary multiples because that is what users
# expect from a RAM disk ("2G" -> 2 GiB).  "KB"/"MB"/... are decimal, and the
# explicit "KiB"/"MiB"/... are binary.
_UNITS = {
    "": 1,
    "B": 1,
    "K": KiB,
    "KIB": KiB,
    "KB": 1000,
    "M": MiB,
    "MIB": MiB,
    "MB": 1000**2,
    "G": GiB,
    "GIB": GiB,
    "GB": 1000**3,
    "T": TiB,
    "TIB": TiB,
    "TB": 1000**4,
    "P": PiB,
    "PIB": PiB,
    "PB": 1000**5,
}

_DISPLAY_UNITS = (
    (PiB, "PiB"),
    (TiB, "TiB"),
    (GiB, "GiB"),
    (MiB, "MiB"),
    (KiB, "KiB"),
)


def parse_size(text: str, base: Optional[int] = None) -> int:
    """Parse a human readable size into bytes.

    ``base`` is required when the value is a percentage (``"60%"``).  Raises
    :class:`SizeError` for anything that cannot be interpreted.
    """
    if text is None:
        raise SizeError("размер не задан")

    raw = str(text).strip()
    match = _SIZE_RE.match(raw)
    if not match:
        raise SizeError(
            "не удалось разобрать размер %r; примеры: 512M, 2G, 1.5GiB, 60%%" % raw
        )

    number = match.group(1).replace(",", ".")
    unit = match.group(2).upper()

    try:
        value = float(number)
    except ValueError:  # pragma: no cover - regex already guarantees a number
        raise SizeError("некорректное число в размере %r" % raw)

    if unit == "%":
        if base is None:
            raise SizeError(
                "проценты можно использовать только вместе с доступным объёмом"
            )
        if not 0 < value <= 100:
            raise SizeError("процент должен быть больше 0 и не больше 100")
        return int(base * value / 100.0)

    if unit not in _UNITS:
        raise SizeError(
            "неизвестная единица измерения %r; используйте B, K, M, G, T, KiB, MiB, GiB"
            % match.group(2)
        )

    result = value * _UNITS[unit]
    if result < 0:
        raise SizeError("размер не может быть отрицательным")
    return int(result)


def format_size(value: Optional[int], precise: bool = True) -> str:
    """Format a byte count using binary units (``1.50 GiB``)."""
    if value is None:
        return "?"
    value = int(value)
    if value < 0:
        return "-" + format_size(-value, precise)
    if value < KiB:
        return "%d B" % value
    for factor, suffix in _DISPLAY_UNITS:
        if value >= factor:
            amount = value / factor
            if precise:
                return "%.2f %s" % (amount, suffix)
            if amount >= 10:
                return "%.0f %s" % (amount, suffix)
            return "%.1f %s" % (amount, suffix)
    return "%d B" % value  # pragma: no cover


def round_down(value: int, block: int) -> int:
    if block <= 0:
        return value
    return value - (value % block)


def round_up(value: int, block: int) -> int:
    if block <= 0:
        return value
    return round_down(value + block - 1, block)


@dataclass(frozen=True)
class SizePlan:
    """Result of validating a user supplied size."""

    requested: int
    size: int
    available: int
    reserve: int
    block_size: int

    @property
    def selectable(self) -> int:
        return max(0, self.available - self.reserve)

    @property
    def overhead(self) -> int:
        return self.available - self.size


def compute_reserve(kind: str, total: Optional[int], available: int) -> int:
    """Return a safety reserve (bytes) that is left untouched in the memory pool."""
    total = total or available
    if kind == "ram":
        reserve = max(512 * MiB, int(total * 0.08))
    else:
        reserve = max(256 * MiB, int(total * 0.05))
    # Never let the reserve consume the whole pool: keep at least 16 MiB usable.
    reserve = min(reserve, max(0, available - 16 * MiB))
    return int(reserve)


def plan_size(
    request: str,
    *,
    available: int,
    reserve: int = 0,
    block_size: int = 1,
    minimum: int = 1,
) -> SizePlan:
    """Validate a requested size against the available memory.

    A percentage request is interpreted relative to the *selectable* amount
    (``available - reserve``) so that "50%" can never violate the reserve.
    """
    selectable = max(0, available - reserve)
    if selectable < minimum:
        raise SizeError(
            "недостаточно доступной памяти: доступно %s, резерв %s; "
            "уменьшите резерв (--reserve) или закройте программы"
            % (format_size(available), format_size(reserve))
        )

    requested = parse_size(request, base=selectable)
    if requested <= 0:
        raise SizeError("размер должен быть больше нуля")
    if requested > selectable:
        raise SizeError(
            "запрошено %s, но с учётом резерва %s доступно только %s "
            "(доступно всего %s)"
            % (
                format_size(requested),
                format_size(reserve),
                format_size(selectable),
                format_size(available),
            )
        )

    size = round_down(requested, block_size)
    if size < minimum:
        raise SizeError(
            "после выравнивания размер стал меньше минимального (%s); "
            "выберите размер не меньше %s"
            % (format_size(minimum), format_size(round_up(minimum, block_size)))
        )
    return SizePlan(
        requested=requested,
        size=size,
        available=available,
        reserve=reserve,
        block_size=block_size,
    )


def default_size(available: int, reserve: int = 0, block_size: int = 1) -> int:
    """A pleasant default: half of the selectable memory, block aligned."""
    selectable = max(0, available - reserve)
    return round_down(selectable // 2, block_size)
