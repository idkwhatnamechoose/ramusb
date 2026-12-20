"""Interactive wizard used when ramusb is started without arguments."""

from __future__ import annotations

import os
from typing import Callable, List, Optional

from .compat import (
    IS_WINDOWS,
    backend_label,
    geteuid,
    normalize_mountpoint,
    ram_backend_choices,
    vram_backend,
)
from .detect import Pool, describe_available, detect_all
from .devices.base import BLOCK_SIZE
from .errors import RamusbError, SizeError
from .session import MountSpec, default_mountpoint, select_ram_backend
from .sizing import compute_reserve, default_size, format_size, plan_size

InputFn = Callable[[str], str]


def _ask(prompt: str, default: str, input_fn: InputFn) -> str:
    suffix = " [%s]" % default if default else ""
    try:
        answer = input_fn("%s%s: " % (prompt, suffix))
    except EOFError:
        return default
    answer = (answer or "").strip()
    return answer if answer else default


def _ask_choice(
    prompt: str,
    choices: List[str],
    default: str,
    input_fn: InputFn,
    output_fn: Callable[[str], None],
) -> str:
    while True:
        answer = _ask(prompt + " (%s)" % "/".join(choices), default, input_fn).lower()
        if answer in choices:
            return answer
        output_fn("Не понял %r. Допустимо: %s" % (answer, ", ".join(choices)))


def _print_pools(pools: List[Pool], output_fn: Callable[[str], None]) -> None:
    output_fn("")
    output_fn("Доступная память:")
    for number, pool in enumerate(pools, start=1):
        reserve = compute_reserve(pool.kind, pool.total, pool.available_bytes())
        maximum = max(0, pool.available_bytes() - reserve)
        note = ""
        if pool.available is None:
            note = " (свободный объём неизвестен, взято всего)"
        output_fn(
            "  [%d] %-46s %s%s; резерв %s → максимум %s"
            % (
                number,
                pool.title,
                describe_available(pool),
                note,
                format_size(reserve),
                format_size(maximum),
            )
        )
    output_fn("")


def run_wizard(
    *,
    input_fn: InputFn = input,
    output_fn: Callable[[str], None] = print,
) -> Optional[MountSpec]:
    """Ask the user for a pool, size, mountpoint and backend."""
    pools = detect_all()
    if not pools:
        raise RamusbError("не удалось определить доступную RAM или VRAM")

    output_fn("=== ramusb: RAM/VRAM как накопитель ===")
    _print_pools(pools, output_fn)

    while True:
        raw = _ask("Выберите память", "1", input_fn)
        try:
            choice = int(raw)
        except ValueError:
            choice = 0
        if 1 <= choice <= len(pools):
            pool = pools[choice - 1]
            break
        output_fn("Введите номер от 1 до %d" % len(pools))

    available = pool.available_bytes()
    reserve = compute_reserve(pool.kind, pool.total, available)
    selectable = max(0, available - reserve)
    if selectable < BLOCK_SIZE:
        raise RamusbError(
            "слишком мало доступной памяти после резерва: %s; закройте "
            "программы или уменьшите резерв" % format_size(selectable)
        )
    suggested = default_size(available, reserve, BLOCK_SIZE)
    if suggested <= 0:
        suggested = min(selectable, 64 * 1024 * 1024)

    output_fn("")
    while True:
        raw = _ask(
            "Размер (например 2G, 512M, 60%% или Enter = %s)" % format_size(suggested),
            format_size(suggested),
            input_fn,
        )
        try:
            plan = plan_size(
                raw,
                available=available,
                reserve=reserve,
                block_size=BLOCK_SIZE,
                minimum=BLOCK_SIZE,
            )
            size = plan.size
            break
        except SizeError as exc:
            output_fn("Ошибка: %s" % exc)

    default_path = default_mountpoint(pool.kind)
    path = _ask(
        "Точка монтирования (каталог или буква диска R:)"
        if IS_WINDOWS
        else "Каталог для монтирования",
        default_path,
        input_fn,
    )
    path = normalize_mountpoint(path)

    backend = vram_backend()
    provider = "auto"
    lazy = False
    if pool.kind == "ram":
        backend = _ask_choice(
            "Бэкенд",
            ram_backend_choices(),
            "auto",
            input_fn,
            output_fn,
        )
        backend = select_ram_backend(backend)
        if backend == "tmpfs" and geteuid() != 0:
            output_fn(
                "Внимание: tmpfs требует root — запустите sudo ramusb ... "
                "или выберите fuse."
            )
    else:
        output_fn("Провайдер GPU: auto (CUDA, затем OpenCL)")

    output_fn("")
    output_fn("Итого:")
    output_fn("  память:      %s" % pool.title)
    output_fn("  размер:      %s" % format_size(size))
    output_fn("  каталог:     %s" % path)
    if pool.kind == "ram":
        output_fn("  бэкенд:      %s" % backend_label(backend))
    else:
        output_fn("  провайдер:   %s через %s" % (provider, vram_backend()))
    if not IS_WINDOWS and os.path.exists(path):
        try:
            existing = os.listdir(path)
        except OSError:
            existing = []
        if existing:
            output_fn("  внимание: каталог не пуст, его содержимое будет скрыто")

    answer = _ask("Смонтировать? (y/n)", "y", input_fn).lower()
    if answer not in ("y", "yes", "д", "да"):
        output_fn("Отменено.")
        return None

    return MountSpec(
        kind=pool.kind,
        pool=pool,
        size=size,
        mountpoint=path,
        backend=backend,
        provider=provider,
        lazy=lazy,
        gpu_index=pool.index,
    )
