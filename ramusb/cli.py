"""Command line interface for ramusb."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from typing import List, Optional

from . import __version__
from .compat import (
    IS_LINUX,
    IS_WINDOWS,
    default_mountpoint,
    geteuid,
    is_elevated,
    normalize_mountpoint,
    vram_backend,
)
from .detect import (
    Pool,
    describe_available,
    detect_all,
    detect_ram,
    detect_vram,
    find_pool,
)
from .errors import BackendError, RamusbError, SizeError
from .mounts import RamusbMount, ramusb_mounts, unmount
from .session import (
    MountSpec,
    Session,
    open_ram,
    open_vram,
    select_ram_backend,
    validate_size,
)
from .sizing import compute_reserve, format_size, parse_size
from .tui import run_wizard

LOG = logging.getLogger("ramusb")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ramusb",
        description=(
            "Использовать оперативную память (RAM) или память видеокарты (VRAM) "
            "как накопитель с вручную выбранным размером."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Примеры:\n"
            "  ramusb                        интерактивный выбор\n"
            "  ramusb list                   сколько памяти доступно\n"
            "  ramusb mount ram -s 2G -p /mnt/ramusb-ram\n"
            "  sudo ramusb mount ram -s 4G   RAM-диск через tmpfs (быстрее)\n"
            "  ramusb mount vram -s 6G       VRAM видеокарты 0 через FUSE\n"
            "  ramusb status                 что сейчас смонтировано\n"
            "  ramusb gui                    графический интерфейс\n"
            "  ramusb umount /mnt/ramusb-ram\n"
        ),
    )
    parser.add_argument(
        "-v", "--verbose", action="count", default=0, help="подробный вывод"
    )
    parser.add_argument("--version", action="version", version="ramusb " + __version__)
    subparsers = parser.add_subparsers(dest="command")

    p_list = subparsers.add_parser(
        "list", help="показать доступную RAM и VRAM и допустимые размеры"
    )
    p_list.add_argument("--json", action="store_true", help="вывод в JSON")

    p_mount = subparsers.add_parser("mount", help="смонтировать накопитель")
    p_mount.add_argument("target", choices=("ram", "vram"), help="тип памяти")
    p_mount.add_argument(
        "--size",
        "-s",
        required=True,
        help="размер: 512M, 2G, 1.5GiB, 60%% от доступного",
    )
    p_mount.add_argument(
        "--path",
        "-p",
        default=None,
        help="каталог монтирования (Linux) или буква диска R: (Windows)",
    )
    p_mount.add_argument(
        "--backend",
        "-b",
        choices=("auto", "tmpfs", "fuse", "winfsp"),
        default="auto",
        help="для RAM: tmpfs/FUSE в Linux, WinFsp в Windows",
    )
    p_mount.add_argument(
        "--provider",
        choices=("auto", "cuda", "opencl"),
        default="auto",
        help="для VRAM: как выделять память GPU",
    )
    p_mount.add_argument(
        "--gpu", "-g", type=int, default=None, help="номер GPU (по умолчанию 0)"
    )
    p_mount.add_argument(
        "--reserve",
        default=None,
        help="сколько памяти оставить свободным (по умолчанию 8%% RAM / 5%% VRAM)",
    )
    p_mount.add_argument(
        "--lazy",
        action="store_true",
        help="VRAM: выделять память по мере записи, а не сразу",
    )
    p_mount.add_argument(
        "--allow-other",
        action="store_true",
        help="разрешить доступ другим пользователям (только Linux/FUSE)",
    )
    p_mount.add_argument(
        "--force",
        action="store_true",
        help="монтировать поверх непустого каталога",
    )
    p_mount.add_argument(
        "--detach",
        action="store_true",
        help="только для tmpfs: смонтировать и сразу выйти",
    )

    p_umount = subparsers.add_parser("umount", help="отмонтировать накопитель")
    p_umount.add_argument("path")
    p_umount.add_argument(
        "--lazy", "-z", action="store_true", help="ленивое отмонтирование (-z)"
    )

    p_status = subparsers.add_parser(
        "status", help="показать смонтированные ramusb-накопители"
    )
    p_status.add_argument("--json", action="store_true")

    subparsers.add_parser("doctor", help="проверить окружение (FUSE, GPU, root)")
    subparsers.add_parser("wizard", help="интерактивный выбор памяти и размера")
    subparsers.add_parser("gui", help="графический интерфейс")
    return parser


# --------------------------------------------------------------------- helpers
def _configure_stdio() -> None:
    """Make Russian output safe on Windows consoles and redirected pipes."""
    if IS_WINDOWS:
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleOutputCP(65001)
            kernel32.SetConsoleCP(65001)
        except Exception:  # pragma: no cover - unusual console setup
            pass
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # pragma: no cover - captured streams
            pass


def _configure_logging(verbose: int) -> None:
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )


def _pool_reserve(pool: Pool, override: Optional[str]) -> int:
    available = pool.available_bytes()
    if override is None:
        return compute_reserve(pool.kind, pool.total, available)
    reserve = parse_size(override)
    if reserve > available:
        raise SizeError(
            "резерв (%s) больше доступной памяти (%s)"
            % (format_size(reserve), format_size(available))
        )
    return reserve


def _check_platform() -> None:
    if not (IS_LINUX or IS_WINDOWS):
        raise RamusbError("ramusb поддерживает Linux и Windows")


def _print_pool_table(pools: List[Pool]) -> None:
    print("Доступная память:")
    for pool in pools:
        reserve = compute_reserve(pool.kind, pool.total, pool.available_bytes())
        selectable = max(0, pool.available_bytes() - reserve)
        note = (
            "  (свободный объём VRAM неизвестен, берём весь)"
            if pool.available is None and pool.kind == "vram"
            else ""
        )
        print("  %-42s %s%s" % (pool.title, describe_available(pool), note))
        print(
            "    резерв: %-10s максимум для накопителя: %s"
            % (format_size(reserve), format_size(selectable))
        )


def _session_info(spec: MountSpec, session: Session) -> None:
    print(session.describe())


def _run_session(spec: MountSpec) -> int:
    if IS_WINDOWS and is_elevated():
        print(
            "Внимание: ramusb запущен от администратора. Диск WinFsp будет "
            "виден только программам с такими же правами; запустите ramusb "
            "обычным пользователем.",
            file=sys.stderr,
        )
    if spec.kind == "ram":
        session = open_ram(
            spec.pool,
            spec.size,
            spec.mountpoint,
            spec.backend,
            allow_other=spec.allow_other,
            force=spec.force,
            detach=spec.detach,
        )
    else:
        if spec.detach:
            raise BackendError(
                "VRAM-накопитель обслуживается процессом ramusb и не может "
                "работать в режиме --detach"
            )
        session = open_vram(
            spec.pool,
            spec.size,
            spec.mountpoint,
            provider=spec.provider,
            lazy=spec.lazy,
            allow_other=spec.allow_other,
            force=spec.force,
        )

    _session_info(spec, session)
    if spec.detach:
        if session.server is not None:
            session.close()
            raise BackendError(
                "--detach возможен только для tmpfs: накопитель живёт, "
                "пока работает процесс ramusb"
            )
        session.detached = True
        print("Отмонтировать позже: ramusb umount %s" % session.path)
        return 0

    print("Остановить: Ctrl+C (накопитель будет отмонтирован)")
    try:
        session.run()
    except KeyboardInterrupt:  # pragma: no cover - interactive
        pass
    finally:
        session.close()
    print("Отмонтировано: %s" % session.path)
    return 0


# -------------------------------------------------------------------- commands
def cmd_list(args: argparse.Namespace) -> int:
    _check_platform()
    pools = detect_all()
    if args.json:
        payload = []
        for pool in pools:
            reserve = compute_reserve(pool.kind, pool.total, pool.available_bytes())
            payload.append(
                {
                    "kind": pool.kind,
                    "index": pool.index,
                    "name": pool.name,
                    "total": pool.total,
                    "available": pool.available,
                    "source": pool.source,
                    "reserve": reserve,
                    "max_selectable": max(0, pool.available_bytes() - reserve),
                }
            )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not pools:
        print("Не удалось обнаружить ни RAM, ни VRAM.", file=sys.stderr)
        return 1
    _print_pool_table(pools)
    return 0


def cmd_mount(args: argparse.Namespace) -> int:
    _check_platform()
    if args.target == "ram":
        pool = detect_ram()
        if pool is None:
            raise RamusbError("не удалось определить доступную оперативную память")
        if args.lazy:
            raise RamusbError("--lazy относится только к VRAM")
        backend = select_ram_backend(args.backend)
        if backend == "tmpfs" and geteuid() != 0:
            raise BackendError(
                "tmpfs требует root: sudo ramusb mount ram --size %s"
                " (или --backend fuse)" % args.size
            )
    else:
        pools = detect_vram()
        if not pools:
            raise RamusbError(
                "VRAM не обнаружена (нет nvidia-smi/rocm-smi, CUDA или OpenCL GPU)"
            )
        if args.backend not in ("auto", vram_backend()):
            raise BackendError(
                "--backend относится только к RAM; VRAM всегда использует %s"
                % vram_backend()
            )
        index = args.gpu if args.gpu is not None else pools[0].index
        pool = find_pool(pools, "vram", index)
        backend = vram_backend()

    if args.detach and backend != "tmpfs":
        raise BackendError("--detach возможен только для tmpfs в Linux")
    if IS_WINDOWS and args.allow_other:
        print("Примечание: --allow-other в Windows не нужен и игнорируется.")

    reserve = _pool_reserve(pool, args.reserve)
    size = validate_size(args.size, pool, reserve)
    path = (
        normalize_mountpoint(args.path) if args.path else default_mountpoint(pool.kind)
    )

    spec = MountSpec(
        kind=pool.kind,
        pool=pool,
        size=size,
        mountpoint=path,
        backend=backend,
        provider=args.provider,
        lazy=bool(args.lazy),
        allow_other=bool(args.allow_other),
        force=bool(args.force),
        detach=bool(args.detach),
        gpu_index=pool.index,
    )
    return _run_session(spec)


def cmd_wizard(args: argparse.Namespace) -> int:
    _check_platform()
    spec = run_wizard()
    if spec is None:
        return 0
    return _run_session(spec)


def cmd_umount(args: argparse.Namespace) -> int:
    _check_platform()
    path = normalize_mountpoint(args.path)
    unmount(path, lazy=args.lazy)
    print("Отмонтировано: %s" % path)
    return 0


def _mount_to_dict(mount: RamusbMount) -> dict:
    return {
        "path": mount.path,
        "kind": mount.kind,
        "backend": mount.backend,
        "size": mount.size,
        "source": mount.source,
    }


def cmd_status(args: argparse.Namespace) -> int:
    _check_platform()
    mounts = ramusb_mounts()
    if args.json:
        print(
            json.dumps(
                [_mount_to_dict(m) for m in mounts], ensure_ascii=False, indent=2
            )
        )
        return 0
    if not mounts:
        print("Активных ramusb-накопителей нет.")
        return 0
    print("Смонтированные ramusb-накопители:")
    for mount in mounts:
        size = format_size(mount.size) if mount.size else "—"
        print("  %-32s %-4s %-7s %s" % (mount.path, mount.kind, mount.backend, size))
    return 0


def _doctor_gpu(report) -> None:
    tools = ["nvidia-smi"] if IS_WINDOWS else ["nvidia-smi", "rocm-smi"]
    for tool in tools:
        path = shutil.which(tool)
        report(bool(path), tool, path or "не найден")

    try:
        from .vram import cuda

        cuda_devices = cuda.list_devices()
        report(True, "CUDA", "устройств: %d" % len(cuda_devices))
        for device in cuda_devices:
            print(
                "       GPU %d: %s, всего %s, свободно %s"
                % (
                    device["index"],
                    device["name"],
                    format_size(device["total"]),
                    format_size(device["free"]),
                )
            )
    except Exception as exc:
        report(False, "CUDA", str(exc))

    try:
        from .vram import opencl

        opencl_devices = opencl.list_devices()
        report(True, "OpenCL", "GPU: %d" % len(opencl_devices))
        for device in opencl_devices:
            print(
                "       GPU %d: %s (%s), всего %s"
                % (
                    device.index,
                    device.name,
                    device.vendor,
                    format_size(device.global_mem),
                )
            )
    except Exception as exc:
        report(False, "OpenCL", str(exc))


def cmd_doctor(args: argparse.Namespace) -> int:
    print("ramusb %s" % __version__)
    print("Python: %s" % sys.version.split()[0])
    print("Платформа: %s" % sys.platform)

    def report(ok: bool, title: str, detail: str = "") -> None:
        print("  [%s] %-34s %s" % ("OK" if ok else "!!", title, detail))

    if IS_WINDOWS:
        from .windows import winfsp_available

        report(True, "Windows", "поддерживается")
        elevated = is_elevated()
        report(
            not elevated,
            "Права администратора",
            (
                "нет — рекомендуется"
                if not elevated
                else "есть — диск может быть не виден обычному Проводнику"
            ),
        )
        ok_winfsp, winfsp_info = winfsp_available()
        report(ok_winfsp, "WinFsp (драйвер и DLL)", winfsp_info)
        ram = detect_ram()
        report(
            bool(ram),
            "RAM",
            describe_available(ram) if ram else "GlobalMemoryStatusEx недоступен",
        )
    else:
        from .fuse.server import fuse_available

        report(IS_LINUX, "Linux (tmpfs/FUSE/proc)", sys.platform)
        report(
            os.path.exists("/dev/fuse"),
            "/dev/fuse",
            "есть" if os.path.exists("/dev/fuse") else "нет",
        )
        ok_fuse, fuse_info = fuse_available()
        report(ok_fuse, "FUSE", fuse_info)
        report(
            geteuid() == 0,
            "root (нужен для tmpfs)",
            "да" if geteuid() == 0 else "нет — используйте fuse или sudo",
        )
        ram = detect_ram()
        report(
            bool(ram),
            "RAM",
            describe_available(ram) if ram else "не удалось прочитать /proc/meminfo",
        )

    _doctor_gpu(report)

    mounts = ramusb_mounts()
    print("Активные накопители: %d" % len(mounts))
    for mount in mounts:
        print("  %s (%s, %s)" % (mount.path, mount.kind, mount.backend))
    if IS_WINDOWS:
        print(
            "\nПодсказка: для работы нужен установленный WinFsp "
            "(https://winfsp.dev/); буква диска выбирается автоматически."
        )
    else:
        print(
            "\nПодсказка: без root RAM-диск монтируется через FUSE; с sudo — "
            "через tmpfs (быстрее)."
        )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(getattr(args, "verbose", 0))
    try:
        if args.command in (None, "wizard"):
            return cmd_wizard(args)
        if args.command == "list":
            return cmd_list(args)
        if args.command == "mount":
            return cmd_mount(args)
        if args.command == "umount":
            return cmd_umount(args)
        if args.command == "status":
            return cmd_status(args)
        if args.command == "doctor":
            return cmd_doctor(args)
        if args.command == "gui":
            try:
                from .gui import main as gui_main
            except Exception as exc:
                raise RamusbError("графический интерфейс недоступен: %s" % exc) from exc
            return gui_main()
        parser.print_help()
        return 0
    except RamusbError as exc:
        print("Ошибка: %s" % exc, file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:  # pragma: no cover - interactive
        print("\nПрервано.", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
