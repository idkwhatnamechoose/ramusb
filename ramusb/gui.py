"""Graphical desktop interface for ramusb.

The GUI is intentionally built with Tkinter from the standard library: the
standalone Windows build already ships Python, so no extra runtime is needed.
All slow work (memory detection, NVIDIA/OpenCL probing, mounting) runs in
background threads and reports back to the Tk event loop through a queue.
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk
from typing import Callable, List, Optional

from . import __version__
from .compat import (
    IS_WINDOWS,
    default_mountpoint,
    free_drive_letters,
    geteuid,
    is_elevated,
    normalize_mountpoint,
)
from .detect import Pool, detect_all
from .devices.base import BLOCK_SIZE
from .errors import SizeError
from .mounts import RamusbMount, ramusb_mounts, unmount
from .session import MountSpec, open_ram, open_vram, select_ram_backend
from .sizing import (
    MiB,
    compute_reserve,
    default_size,
    format_size,
    plan_size,
)

BG = "#0b0d12"
SURFACE = "#11141c"
CARD = "#171b26"
CARD_ACTIVE = "#1b2030"
CARD_HOVER = "#1f2535"
BORDER = "#272d3d"
TEXT = "#eef1f7"
MUTED = "#8c94a8"
ACCENT = "#7c6cff"
ACCENT_DARK = "#6557d8"
ACCENT_SOFT = "#9d92ff"
GREEN = "#22d3a6"
RED = "#ff5d73"
AMBER = "#ffb454"
MONO = "Consolas" if IS_WINDOWS else "DejaVu Sans Mono"
UI = "Segoe UI" if IS_WINDOWS else "DejaVu Sans"


def _size_text(value: int) -> str:
    """Compact exact size for the entry field (``2G``, ``1536M``, ...)."""
    value = int(value)
    if value and value % (1024 * MiB) == 0:
        return "%dG" % (value // (1024 * MiB))
    if value and value % MiB == 0:
        return "%dM" % (value // MiB)
    return format_size(value, precise=False)


def _human(value: Optional[int]) -> str:
    return format_size(value, precise=False) if value is not None else "?"


def _chip_image(size: int = 64) -> tk.PhotoImage:
    image = tk.PhotoImage(width=size, height=size)
    image.put(BG, to=(0, 0, size, size))
    margin = max(1, size // 16)
    image.put(ACCENT, to=(margin, margin, size - margin, size - margin))
    inner = max(margin + 2, size // 6)
    image.put(BG, to=(inner, inner, size - inner, size - inner))
    bar_left = inner + max(2, size // 14)
    bar_right = size - inner - max(2, size // 14)
    third = max(2, (size - 2 * inner) // 5)
    image.put(ACCENT, to=(bar_left, inner + third, bar_right, inner + 2 * third))
    image.put(GREEN, to=(bar_left, inner + 2 * third + 2, bar_right, inner + 3 * third))
    image.put(
        TEXT,
        to=(
            bar_left,
            inner + 3 * third + 4,
            bar_right,
            inner + 4 * third + 2,
        ),
    )
    return image


class PoolCard(tk.Frame):
    """Clickable card describing one RAM/VRAM pool."""

    def __init__(self, master: tk.Misc, pool: Pool, on_select: Callable) -> None:
        super().__init__(
            master,
            bg=CARD,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=BORDER,
        )
        self.pool = pool
        self.on_select = on_select
        self.available = pool.available_bytes()
        self.reserve = compute_reserve(pool.kind, pool.total, self.available)
        self.max_size = max(0, self.available - self.reserve)
        self.selected = False
        self._bar: Optional[tk.Canvas] = None

        body = tk.Frame(self, bg=CARD)
        body.pack(fill="both", expand=True, padx=16, pady=13)

        top = tk.Frame(body, bg=CARD)
        top.pack(fill="x")
        self.radio = tk.Canvas(top, width=20, height=20, bg=CARD, highlightthickness=0)
        self.radio.pack(side="left", padx=(0, 9))
        title = tk.Label(
            top,
            text=pool.title,
            bg=CARD,
            fg=TEXT,
            font=(UI, 11, "bold"),
            anchor="w",
        )
        title.pack(side="left")
        badge_text = "RAM" if pool.kind == "ram" else "VRAM"
        badge = tk.Label(
            top,
            text=badge_text,
            bg="#222839",
            fg=ACCENT_SOFT if pool.kind == "ram" else GREEN,
            font=(UI, 8, "bold"),
            padx=7,
            pady=2,
        )
        badge.pack(side="right")

        value_row = tk.Frame(body, bg=CARD)
        value_row.pack(fill="x", pady=(11, 4))
        tk.Label(
            value_row,
            text=_human(self.available),
            bg=CARD,
            fg=TEXT,
            font=(UI, 17, "bold"),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            value_row,
            text="доступно",
            bg=CARD,
            fg=MUTED,
            font=(UI, 9),
            anchor="w",
        ).pack(side="left", padx=(7, 0), pady=(4, 0))

        bar = tk.Canvas(body, height=7, bg=CARD, highlightthickness=0)
        bar.pack(fill="x", pady=(5, 7))
        self._bar = bar
        bar.bind("<Configure>", lambda _event: self._draw_bar())

        bottom = tk.Frame(body, bg=CARD)
        bottom.pack(fill="x")
        total = pool.total if pool.total is not None else self.available
        tk.Label(
            bottom,
            text="всего %s" % _human(total),
            bg=CARD,
            fg=MUTED,
            font=(UI, 8),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            bottom,
            text="макс. %s" % _human(self.max_size),
            bg=CARD,
            fg=GREEN,
            font=(UI, 8, "bold"),
            anchor="e",
        ).pack(side="right")

        self._bind_tree(self)

    def _bind_tree(self, widget: tk.Misc) -> None:
        widget.bind("<Button-1>", self._clicked)
        widget.bind("<Enter>", self._enter)
        widget.bind("<Leave>", self._leave)
        for child in widget.winfo_children():
            self._bind_tree(child)

    def _clicked(self, _event=None) -> None:
        self.on_select(self.pool)

    def _enter(self, _event=None) -> None:
        if not self.selected:
            self.configure(highlightbackground=CARD_HOVER)

    def _leave(self, _event=None) -> None:
        if not self.selected:
            self.configure(highlightbackground=BORDER)

    def _draw_bar(self) -> None:
        bar = self._bar
        if bar is None:
            return
        bar.delete("all")
        width = max(1, bar.winfo_width())
        height = 7
        total = self.pool.total if self.pool.total else self.available
        total = max(1, total)
        bar.create_rectangle(0, 0, width, height, fill="#252b3a", outline="")
        filled = max(0, min(width, int(width * self.available / total)))
        if filled:
            bar.create_rectangle(0, 0, filled, height, fill=ACCENT, outline="")
        marker = max(0, min(width, int(width * self.max_size / total)))
        if marker:
            bar.create_rectangle(
                max(0, marker - 1),
                0,
                min(width, marker + 1),
                height,
                fill=GREEN,
                outline="",
            )

    def set_selected(self, selected: bool) -> None:
        self.selected = selected
        self.configure(
            highlightbackground=ACCENT if selected else BORDER,
            highlightthickness=2 if selected else 1,
        )
        self.radio.delete("all")
        if selected:
            self.radio.create_oval(2, 2, 18, 18, fill=ACCENT, outline="")
            self.radio.create_oval(7, 7, 13, 13, fill=BG, outline="")
        else:
            self.radio.create_oval(2, 2, 18, 18, outline=MUTED, width=1)


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.pools: List[Pool] = []
        self.selected: Optional[Pool] = None
        self.cards: List[PoolCard] = []
        self.sessions: dict = {}
        self.serve_threads: List[threading.Thread] = []
        self.mounts: List[RamusbMount] = []
        self.mounting = False
        self.backend_ok = False
        self.backend_detail = ""
        self.fuse_ok = False
        self.tmpfs_ok = False
        self.max_size = 0
        self.reserve = 0
        self.available = 0
        self.current_plan = None
        self._updating = False
        self._validate_job = None
        self._alive = True

        self.size_var = tk.StringVar()
        self.path_var = tk.StringVar(value=default_mountpoint("ram"))
        self.provider_var = tk.StringVar(value="auto")
        self.lazy_var = tk.BooleanVar(value=False)
        self.scale_var = tk.DoubleVar(value=0)
        self.status_var = tk.StringVar(value="Проверяю окружение…")
        self.hint_var = tk.StringVar(value="")
        self.count_var = tk.StringVar(value="0")

        self._setup_fonts()
        self._setup_style()
        self._build_ui()
        self.root.after(80, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._refresh_async()

    # ------------------------------------------------------------------ setup
    def _setup_fonts(self) -> None:
        try:
            import tkinter.font as tkfont

            for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
                font = tkfont.nametofont(name)
                font.configure(family=UI, size=10)
            tkfont.nametofont("TkHeadingFont").configure(
                family=UI, size=10, weight="bold"
            )
        except Exception:  # pragma: no cover - font setup is best effort
            pass

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:  # pragma: no cover - platform specific
            pass
        style.configure(
            "TCombobox",
            fieldbackground=SURFACE,
            background=SURFACE,
            foreground=TEXT,
            arrowcolor=TEXT,
            bordercolor=BORDER,
            lightcolor=SURFACE,
            darkcolor=SURFACE,
            insertcolor=TEXT,
            padding=(8, 6),
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", SURFACE), ("disabled", CARD)],
            foreground=[("readonly", TEXT), ("disabled", MUTED)],
            selectbackground=[("readonly", SURFACE)],
            selectforeground=[("readonly", TEXT)],
            bordercolor=[("focus", ACCENT)],
        )
        style.configure(
            "Horizontal.TScale",
            background=CARD,
            troughcolor=BG,
            bordercolor=CARD,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            sliderlength=18,
        )
        style.configure(
            "TCheckbutton",
            background=CARD,
            foreground=TEXT,
            font=(UI, 9),
            focuscolor=CARD,
        )
        style.map(
            "TCheckbutton",
            background=[("active", CARD)],
            foreground=[("disabled", MUTED)],
        )
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
        self.root.option_add("*TCombobox*Listbox.font", (UI, 10))

    def _build_ui(self) -> None:
        self.root.title("ramusb — RAM/VRAM диск")
        self.root.configure(bg=BG)
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = max(820, min(1040, screen_w - 60))
        height = max(640, min(820, screen_h - 80))
        self.root.geometry("%dx%d" % (width, height))
        self.root.minsize(min(900, width), min(680, height))
        self.icon = _chip_image(32)
        try:
            self.root.iconphoto(True, self.icon)
        except tk.TclError:  # pragma: no cover
            pass

        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=28, pady=(22, 8))
        self.logo_image = _chip_image(46)
        logo = tk.Label(header, image=self.logo_image, bg=BG)
        logo.pack(side="left", padx=(0, 12))
        self._logo = logo
        title_box = tk.Frame(header, bg=BG)
        title_box.pack(side="left")
        tk.Label(
            title_box,
            text="ramusb",
            bg=BG,
            fg=TEXT,
            font=(UI, 25, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            title_box,
            text="RAM и VRAM как быстрый диск  ·  размер выбираете вы",
            bg=BG,
            fg=MUTED,
            font=(UI, 9),
            anchor="w",
        ).pack(anchor="w", pady=(1, 0))

        right = tk.Frame(header, bg=BG)
        right.pack(side="right")
        self.status_badge = tk.Label(
            right,
            text="Проверяю…",
            bg=CARD,
            fg=MUTED,
            font=(UI, 9, "bold"),
            padx=12,
            pady=7,
        )
        self.status_badge.pack(side="right")
        self.refresh_btn = self._button(
            right, "Обновить", self._refresh_async, bg=CARD, fg=TEXT, padx=12
        )
        self.refresh_btn.pack(side="right", padx=(0, 8))

        self.banner: Optional[tk.Frame] = None
        self._build_banner()

        content = tk.Frame(self.root, bg=BG)
        content.pack(fill="both", expand=True, padx=28, pady=(6, 4))
        content.grid_columnconfigure(0, weight=5, minsize=360)
        content.grid_columnconfigure(1, weight=6, minsize=420)
        content.grid_rowconfigure(0, weight=1)

        left = tk.Frame(content, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        right_col = tk.Frame(content, bg=BG)
        right_col.grid(row=0, column=1, sticky="nsew")

        self._section(left, "01", "ПАМЯТЬ")
        self.pool_box = tk.Frame(left, bg=BG)
        self.pool_box.pack(fill="x", pady=(8, 0))
        self.pool_note = tk.Label(
            left,
            text="",
            bg=BG,
            fg=MUTED,
            font=(UI, 8),
            justify="left",
            anchor="w",
            wraplength=390,
        )
        self.pool_note.pack(fill="x", pady=(12, 0))

        self._build_settings(right_col)
        self._build_mounts()

        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", padx=28, pady=(4, 12))
        tk.Label(
            footer,
            text="ramusb %s" % __version__,
            bg=BG,
            fg=MUTED,
            font=(UI, 8),
        ).pack(side="left")
        tk.Label(
            footer,
            text="Данные живут в памяти и исчезают после отмонтирования",
            bg=BG,
            fg=MUTED,
            font=(UI, 8),
        ).pack(side="right")

    def _build_banner(self) -> None:
        if not (IS_WINDOWS and is_elevated()):
            return
        banner = tk.Frame(
            self.root,
            bg="#33270f",
            highlightthickness=1,
            highlightbackground="#6b4c16",
        )
        label = tk.Label(
            banner,
            text=(
                "Запущено от имени администратора: WinFsp создаст диск в "
                "отдельном пространстве имён, и обычный Проводник его не увидит. "
                "Запустите ramusb-gui без прав администратора."
            ),
            bg="#33270f",
            fg=AMBER,
            font=(UI, 9),
            justify="left",
            anchor="w",
            wraplength=900,
            padx=14,
            pady=10,
        )
        label.pack(fill="x")
        banner.pack(fill="x", padx=28, pady=(0, 8))
        self.banner = banner

    def _section(self, parent: tk.Misc, number: str, title: str) -> None:
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x")
        tk.Label(row, text=number, bg=BG, fg=ACCENT, font=(UI, 9, "bold")).pack(
            side="left"
        )
        tk.Label(
            row,
            text=title,
            bg=BG,
            fg=MUTED,
            font=(UI, 9, "bold"),
        ).pack(side="left", padx=(9, 0))

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable,
        *,
        bg: str = CARD,
        fg: str = TEXT,
        padx: int = 14,
        pady: int = 7,
        font_size: int = 9,
        bold: bool = False,
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=CARD_HOVER,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=padx,
            pady=pady,
            font=(UI, font_size, "bold" if bold else "normal"),
            cursor="hand2",
            highlightthickness=0,
        )

    def _build_settings(self, parent: tk.Misc) -> None:
        self._section(parent, "02", "ПАРАМЕТРЫ")
        card = tk.Frame(
            parent,
            bg=CARD,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        card.pack(fill="both", expand=True, pady=(8, 0))
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=20, pady=17)

        tk.Label(
            inner, text="Размер диска", bg=CARD, fg=TEXT, font=(UI, 10, "bold")
        ).pack(anchor="w")
        size_row = tk.Frame(inner, bg=CARD)
        size_row.pack(fill="x", pady=(7, 0))
        self.size_entry = tk.Entry(
            size_row,
            textvariable=self.size_var,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=ACCENT,
            relief="flat",
            bd=0,
            font=(MONO, 19, "bold"),
            width=9,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            justify="left",
        )
        self.size_entry.pack(side="left", ipady=7, ipadx=9)
        self.size_entry.bind("<KeyRelease>", self._schedule_validate)
        self.size_entry.bind("<Return>", lambda _event: self._start_mount())
        self.hint = tk.Label(
            size_row,
            textvariable=self.hint_var,
            bg=CARD,
            fg=MUTED,
            font=(UI, 8),
            anchor="w",
            justify="left",
            wraplength=270,
        )
        self.hint.pack(side="left", padx=(12, 0), fill="x", expand=True)

        quick = tk.Frame(inner, bg=CARD)
        quick.pack(fill="x", pady=(9, 0))
        for label in ("512M", "1G", "2G", "4G", "50%", "МАКС"):
            action = self._set_max if label == "МАКС" else None
            command = (
                action
                if action is not None
                else (lambda value=label: self._quick_size(value))
            )
            self._button(
                quick,
                label,
                command,
                bg="#202634",
                fg=MUTED,
                padx=9,
                pady=4,
                font_size=8,
            ).pack(side="left", padx=(0, 5))

        self.scale = ttk.Scale(
            inner,
            from_=0,
            to=1,
            variable=self.scale_var,
            command=self._on_scale,
        )
        self.scale.pack(fill="x", pady=(10, 0))

        separator = tk.Frame(inner, bg=BORDER, height=1)
        separator.pack(fill="x", pady=15)

        tk.Label(
            inner,
            text="Точка монтирования",
            bg=CARD,
            fg=TEXT,
            font=(UI, 10, "bold"),
        ).pack(anchor="w")
        path_row = tk.Frame(inner, bg=CARD)
        path_row.pack(fill="x", pady=(7, 0))
        self.path_combo = ttk.Combobox(
            path_row,
            textvariable=self.path_var,
            values=self._path_values(),
            state="normal",
            font=(UI, 10),
            width=24,
        )
        self.path_combo.pack(side="left", fill="x", expand=True)
        self._button(
            path_row,
            "…",
            self._browse_path,
            bg=SURFACE,
            fg=MUTED,
            padx=10,
            pady=5,
            font_size=12,
        ).pack(side="left", padx=(6, 0))
        tk.Label(
            inner,
            text=self._path_hint(),
            bg=CARD,
            fg=MUTED,
            font=(UI, 8),
            anchor="w",
        ).pack(fill="x", pady=(5, 0))

        options = tk.Frame(inner, bg=CARD)
        options.pack(fill="x", pady=(13, 0))
        tk.Label(options, text="Память GPU", bg=CARD, fg=MUTED, font=(UI, 8)).pack(
            side="left"
        )
        self.provider_combo = ttk.Combobox(
            options,
            textvariable=self.provider_var,
            values=("auto", "cuda", "opencl"),
            state="disabled",
            width=8,
            font=(UI, 9),
        )
        self.provider_combo.pack(side="left", padx=(7, 0))
        self.lazy_check = ttk.Checkbutton(
            options,
            text="ленивое выделение",
            variable=self.lazy_var,
            state="disabled",
        )
        self.lazy_check.pack(side="right")

        self.error_label = tk.Label(
            inner,
            text="",
            bg=CARD,
            fg=RED,
            font=(UI, 8),
            anchor="w",
            justify="left",
            wraplength=450,
        )
        self.error_label.pack(fill="x", pady=(10, 0))

        self.mount_btn = tk.Button(
            inner,
            text="Создать диск",
            command=self._start_mount,
            bg=ACCENT,
            fg="white",
            activebackground=ACCENT_DARK,
            activeforeground="white",
            relief="flat",
            bd=0,
            padx=18,
            pady=12,
            font=(UI, 11, "bold"),
            cursor="hand2",
            highlightthickness=0,
            state="disabled",
        )
        self.mount_btn.pack(fill="x", pady=(9, 0))
        tk.Label(
            inner,
            text="После создания диск появится в Проводнике; окно ramusb должно оставаться открытым.",
            bg=CARD,
            fg=MUTED,
            font=(UI, 8),
            anchor="w",
            justify="left",
            wraplength=450,
        ).pack(fill="x", pady=(8, 0))

    def _build_mounts(self) -> None:
        panel = tk.Frame(
            self.root,
            bg=CARD,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        panel.pack(fill="x", padx=28, pady=(6, 6))
        header = tk.Frame(panel, bg=CARD)
        header.pack(fill="x", padx=18, pady=(12, 4))
        tk.Label(
            header,
            text="АКТИВНЫЕ НАКОПИТЕЛИ",
            bg=CARD,
            fg=MUTED,
            font=(UI, 9, "bold"),
        ).pack(side="left")
        self.count_badge = tk.Label(
            header,
            textvariable=self.count_var,
            bg="#222839",
            fg=TEXT,
            font=(UI, 8, "bold"),
            padx=7,
            pady=2,
        )
        self.count_badge.pack(side="left", padx=(8, 0))
        self.status_line = tk.Label(
            panel,
            textvariable=self.status_var,
            bg=CARD,
            fg=MUTED,
            font=(UI, 8),
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.status_line.pack(fill="x", padx=18, pady=(0, 3))
        self.mount_rows = tk.Frame(panel, bg=CARD)
        self.mount_rows.pack(fill="x", padx=18, pady=(0, 12))
        self._render_mounts()

    # ------------------------------------------------------------------ paths
    def _path_values(self) -> List[str]:
        if IS_WINDOWS:
            return ["%s:" % letter for letter in free_drive_letters()]
        values = [
            default_mountpoint("ram"),
            default_mountpoint("vram"),
            os.path.expanduser("~/ramusb-ram"),
        ]
        result = []
        for value in values:
            if value not in result:
                result.append(value)
        return result

    def _path_hint(self) -> str:
        if IS_WINDOWS:
            return (
                "Буква диска (R:) или пустой каталог (C:\\ramdisk). WinFsp обязателен."
            )
        return "Каталог для монтирования. Для FUSE не нужен root."

    def _browse_path(self) -> None:
        initial = self.path_var.get().strip() or os.path.expanduser("~")
        path = filedialog.askdirectory(initialdir=initial, mustexist=False)
        if path:
            self.path_var.set(path)

    # ----------------------------------------------------------------- events
    def _post(self, callback: Callable, *args) -> None:
        self.events.put((callback, args))

    def _poll(self) -> None:
        try:
            while True:
                callback, args = self.events.get_nowait()
                callback(*args)
        except queue.Empty:
            pass
        if self._alive:
            self.root.after(80, self._poll)

    # --------------------------------------------------------------- detection
    def _refresh_async(self) -> None:
        if self.mounting:
            return
        self._set_busy(True, "Сканирую память…")
        threading.Thread(target=self._detect_worker, daemon=True).start()

    def _detect_worker(self) -> None:
        pools: List[Pool] = []
        mounts: List[RamusbMount] = []
        backend_ok = False
        detail = ""
        try:
            pools = detect_all()
            mounts = ramusb_mounts()
            if IS_WINDOWS:
                from .windows import winfsp_available

                backend_ok, detail = winfsp_available()
            else:
                from .fuse.server import fuse_available

                backend_ok, detail = fuse_available()
        except Exception as exc:  # pragma: no cover - defensive
            detail = str(exc)
        self._post(self._apply_snapshot, pools, mounts, backend_ok, detail)

    def _apply_snapshot(
        self,
        pools: List[Pool],
        mounts: List[RamusbMount],
        backend_ok: bool,
        detail: str,
    ) -> None:
        previous = (self.selected.kind, self.selected.index) if self.selected else None
        self.pools = pools
        self.mounts = mounts
        self.backend_ok = backend_ok
        self.backend_detail = detail
        if IS_WINDOWS:
            self.fuse_ok = backend_ok
            self.tmpfs_ok = False
        else:
            self.fuse_ok = backend_ok
            self.tmpfs_ok = geteuid() == 0

        if IS_WINDOWS:
            if backend_ok:
                self._badge("WinFsp готов", "ok")
            else:
                self._badge("WinFsp не найден", "error")
        elif self.fuse_ok and self.tmpfs_ok:
            self._badge("FUSE + tmpfs", "ok")
        elif self.fuse_ok:
            self._badge("FUSE готов", "ok")
        elif self.tmpfs_ok:
            self._badge("tmpfs (root)", "ok")
        else:
            self._badge("FUSE не найден", "error")

        self._rebuild_pool_cards()
        if self.pools:
            choice = None
            if previous is not None:
                for pool in self.pools:
                    if (pool.kind, pool.index) == previous:
                        choice = pool
                        break
            if choice is None:
                choice = self.pools[0]
            self._select_pool(choice)
        else:
            self.selected = None
            self.max_size = 0
            self.available = 0
            self.reserve = 0
            self.scale.configure(to=1)
            self.scale_var.set(0)
            self.size_var.set("")
            self.pool_note.configure(
                text="Не удалось найти ни RAM, ни VRAM. Нажмите «Обновить».",
                fg=RED,
            )
            self.provider_combo.configure(state="disabled")
            self.lazy_check.configure(state="disabled")
            self._set_mount_enabled(False)
        self._apply_mounts(mounts)

        if not backend_ok and self.pools:
            self._log("Бэкенд недоступен: %s" % detail, error=True)
        else:
            self._log(
                "Готово: %d пул(ов) памяти, %d диск(ов)" % (len(pools), len(mounts))
            )
        self._set_busy(False)

    def _badge(self, text: str, kind: str) -> None:
        colors = {
            "ok": ("#12352b", GREEN),
            "warn": ("#33270f", AMBER),
            "error": ("#3a1a24", RED),
            "muted": (CARD, MUTED),
        }
        bg, fg = colors.get(kind, colors["muted"])
        self.status_badge.configure(text=text, bg=bg, fg=fg)

    def _rebuild_pool_cards(self) -> None:
        for child in self.pool_box.winfo_children():
            child.destroy()
        self.cards = []
        for pool in self.pools:
            card = PoolCard(self.pool_box, pool, self._select_pool)
            card.pack(fill="x", pady=(0, 9))
            self.cards.append(card)

    def _select_pool(self, pool: Pool) -> None:
        self.selected = pool
        for card in self.cards:
            card.set_selected(
                card.pool.kind == pool.kind and card.pool.index == pool.index
            )
        self.available = pool.available_bytes()
        self.reserve = compute_reserve(pool.kind, pool.total, self.available)
        self.max_size = max(0, self.available - self.reserve)
        max_mib = max(1, self.max_size // MiB)
        self.scale.configure(to=max_mib)
        self.pool_note.configure(
            text=(
                "Резерв системы: %s. Максимум для диска: %s. "
                "Память освобождается после отмонтирования."
                % (format_size(self.reserve, precise=False), _human(self.max_size))
            ),
            fg=MUTED,
        )
        self._sync_options()
        self._set_default_size()
        if not self.path_var.get().strip():
            self.path_var.set(default_mountpoint(pool.kind))
        self._refresh_path_values()

    def _sync_options(self) -> None:
        is_vram = bool(self.selected and self.selected.kind == "vram")
        self.provider_combo.configure(state="readonly" if is_vram else "disabled")
        self.lazy_check.configure(state="normal" if is_vram else "disabled")

    def _refresh_path_values(self) -> None:
        current = self.path_var.get()
        values = self._path_values()
        if current and current not in values:
            values.insert(0, current)
        self.path_combo.configure(values=values)

    def _set_default_size(self) -> None:
        if self.max_size < BLOCK_SIZE:
            self.size_var.set("")
            self._set_mount_enabled(False)
            return
        size = default_size(self.available, self.reserve, BLOCK_SIZE)
        if size < BLOCK_SIZE:
            size = self.max_size
        self._set_size_value(size)

    def _set_size_value(self, size: int) -> None:
        self._updating = True
        try:
            self.size_var.set(_size_text(size))
        finally:
            self._updating = False
        self._validate_size()

    def _quick_size(self, value: str) -> None:
        self.size_var.set(value)
        self._validate_size()

    def _set_max(self) -> None:
        if self.max_size >= BLOCK_SIZE:
            self._set_size_value(self.max_size)

    def _schedule_validate(self, _event=None) -> None:
        if self._updating:
            return
        if self._validate_job is not None:
            try:
                self.root.after_cancel(self._validate_job)
            except tk.TclError:  # pragma: no cover
                pass
        self._validate_job = self.root.after(180, self._validate_size)

    def _on_scale(self, value) -> None:
        if self._updating or not self.selected:
            return
        try:
            mib = int(float(value))
        except (TypeError, ValueError):
            return
        size = max(BLOCK_SIZE, mib * MiB)
        if size > self.max_size:
            size = self.max_size
        self._updating = True
        try:
            self.size_var.set(_size_text(size))
        finally:
            self._updating = False
        self._validate_size()

    def _validate_size(self, show_error: bool = False):
        self._validate_job = None
        if not self.selected:
            self._set_mount_enabled(False)
            return None
        text = self.size_var.get().strip()
        if not text:
            self.hint.configure(fg=MUTED)
            self.hint_var.set("Введите размер, например 2G")
            self._set_mount_enabled(False)
            return None
        try:
            plan = plan_size(
                text,
                available=self.available,
                reserve=self.reserve,
                block_size=BLOCK_SIZE,
                minimum=BLOCK_SIZE,
            )
        except SizeError as exc:
            self.hint.configure(fg=RED)
            self.hint_var.set(str(exc))
            self._set_mount_enabled(False)
            if show_error:
                messagebox.showerror("ramusb — размер", str(exc), parent=self.root)
            return None
        self.current_plan = plan
        percent = 0
        if self.max_size:
            percent = int(round(plan.size * 100.0 / self.max_size))
        self.hint.configure(fg=GREEN)
        self.hint_var.set(
            "= %s  ·  %d%% от максимума" % (format_size(plan.size), percent)
        )
        self.error_label.configure(text="")
        self._set_mount_enabled(self._can_mount(self.selected) and not self.mounting)
        if not self._updating:
            self._updating = True
            try:
                self.scale_var.set(plan.size / MiB)
            finally:
                self._updating = False
        return plan

    def _can_mount(self, pool: Pool) -> bool:
        if IS_WINDOWS:
            return self.backend_ok
        if pool.kind == "ram":
            return self.fuse_ok or self.tmpfs_ok
        return self.fuse_ok

    def _set_mount_enabled(self, enabled: bool) -> None:
        if not hasattr(self, "mount_btn"):
            return
        self.mount_btn.configure(state="normal" if enabled else "disabled")
        self.mount_btn.configure(bg=ACCENT if enabled else "#2b3041")
        self.mount_btn.configure(cursor="hand2" if enabled else "arrow")

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.refresh_btn.configure(state="disabled" if busy else "normal")
        if message:
            self._log(message)
        if busy:
            self._set_mount_enabled(False)

    # ------------------------------------------------------------------ mounts
    def _start_mount(self) -> None:
        if self.mounting or not self.selected:
            return
        plan = self._validate_size(show_error=True)
        if plan is None:
            return
        pool = self.selected
        if not self._can_mount(pool):
            self._log("Нет доступного бэкенда для %s" % pool.kind, error=True)
            return
        raw = self.path_var.get().strip()
        if IS_WINDOWS and len(raw) == 1 and raw.isalpha():
            raw += ":"
        path = normalize_mountpoint(raw or default_mountpoint(pool.kind))
        if not path:
            self._log("Укажите точку монтирования", error=True)
            return

        backend = "winfsp"
        detach = False
        if pool.kind == "ram":
            try:
                backend = select_ram_backend("auto")
            except Exception as exc:
                self._log(str(exc), error=True)
                return
            detach = backend == "tmpfs"
        elif IS_WINDOWS:
            backend = "winfsp"
        else:
            backend = "fuse"

        spec = MountSpec(
            kind=pool.kind,
            pool=pool,
            size=plan.size,
            mountpoint=path,
            backend=backend,
            provider=self.provider_var.get(),
            lazy=bool(self.lazy_var.get()),
            gpu_index=pool.index,
        )
        self.mounting = True
        self.error_label.configure(text="")
        self._log(
            "Создаю %s-диск %s на %s…"
            % (pool.kind.upper(), path, format_size(plan.size))
        )
        self.mount_btn.configure(text="Создаю…", state="disabled", bg="#2b3041")
        thread = threading.Thread(
            target=self._mount_worker,
            args=(spec, backend, detach),
            daemon=True,
        )
        self.serve_threads.append(thread)
        thread.start()

    def _mount_worker(self, spec: MountSpec, backend: str, detach: bool) -> None:
        session = None
        try:
            if spec.kind == "ram":
                try:
                    session = open_ram(
                        spec.pool,
                        spec.size,
                        spec.mountpoint,
                        backend=backend,
                        force=spec.force,
                        detach=detach,
                    )
                except Exception:
                    if backend != "tmpfs" or not self.fuse_ok:
                        raise
                    backend = "fuse"
                    detach = False
                    session = open_ram(
                        spec.pool,
                        spec.size,
                        spec.mountpoint,
                        backend=backend,
                        force=spec.force,
                        detach=False,
                    )
            else:
                session = open_vram(
                    spec.pool,
                    spec.size,
                    spec.mountpoint,
                    provider=spec.provider,
                    lazy=spec.lazy,
                    force=spec.force,
                )
            self._post(self._mounted, session)
            if session.detached:
                return
            session.run()
        except Exception as exc:  # pragma: no cover - interactive
            if session is not None and not getattr(session, "detached", False):
                try:
                    session.close()
                except Exception:
                    pass
            self._post(self._mount_failed, session, exc, traceback.format_exc())
            return
        if session is not None and not getattr(session, "detached", False):
            try:
                session.close()
            except Exception:
                pass
            self._post(self._mount_ended, session)

    def _mounted(self, session) -> None:
        self.mounting = False
        self.sessions[session.path] = session
        self.mount_btn.configure(text="Создать диск")
        self._log("Диск готов: %s" % session.describe())
        self._validate_size()
        self._refresh_path_values()
        self._refresh_mounts_async()

    def _mount_failed(self, session, exc: Exception, tb: str) -> None:
        self.mounting = False
        self.mount_btn.configure(text="Создать диск")
        if session is not None:
            self.sessions.pop(getattr(session, "path", ""), None)
        self._log("Не удалось создать диск: %s" % exc, error=True)
        self._set_mount_enabled(False)
        self._validate_size()
        self.error_label.configure(text=str(exc))
        self._refresh_mounts_async()
        try:
            messagebox.showerror(
                "ramusb — ошибка",
                "%s\n\nПодробности в консоли." % exc,
                parent=self.root,
            )
        except tk.TclError:  # pragma: no cover
            pass
        if tb:
            try:
                print(tb, file=sys.stderr)
            except Exception:  # pragma: no cover - windowed build has no stderr
                pass

    def _mount_ended(self, session) -> None:
        self.sessions.pop(session.path, None)
        self.mounting = False
        self.mount_btn.configure(text="Создать диск")
        self._log("Отмонтировано: %s" % session.path)
        self._validate_size()
        self._refresh_mounts_async()

    def _refresh_mounts_async(self) -> None:
        threading.Thread(target=self._mounts_worker, daemon=True).start()

    def _mounts_worker(self) -> None:
        try:
            mounts = ramusb_mounts()
        except Exception:
            mounts = []
        self._post(self._apply_mounts, mounts)

    def _apply_mounts(self, mounts: List[RamusbMount]) -> None:
        self.mounts = mounts
        self.count_var.set(str(len(mounts)))
        self._render_mounts()

    def _render_mounts(self) -> None:
        for child in self.mount_rows.winfo_children():
            child.destroy()
        if not self.mounts:
            tk.Label(
                self.mount_rows,
                text="Пока ничего не смонтировано",
                bg=CARD,
                fg=MUTED,
                font=(UI, 9),
                anchor="w",
            ).pack(fill="x", pady=6)
            return
        for mount in self.mounts:
            row = tk.Frame(self.mount_rows, bg=CARD)
            row.pack(fill="x", pady=3)
            color = ACCENT if mount.kind == "ram" else GREEN
            tk.Label(
                row,
                text="RAM" if mount.kind == "ram" else "VRAM",
                bg="#222839",
                fg=color,
                font=(UI, 8, "bold"),
                padx=7,
                pady=2,
            ).pack(side="left")
            tk.Label(
                row,
                text=mount.path,
                bg=CARD,
                fg=TEXT,
                font=(MONO, 11, "bold"),
                anchor="w",
            ).pack(side="left", padx=(10, 8))
            details = []
            if mount.size:
                details.append(format_size(mount.size, precise=False))
            if mount.backend:
                details.append(mount.backend)
            tk.Label(
                row,
                text=" · ".join(details),
                bg=CARD,
                fg=MUTED,
                font=(UI, 8),
                anchor="w",
            ).pack(side="left")
            self._button(
                row,
                "Отмонтировать",
                lambda item=mount: self._unmount(item),
                bg=CARD,
                fg=RED,
                padx=10,
                pady=4,
                font_size=8,
            ).pack(side="right")

    def _unmount(self, mount: RamusbMount) -> None:
        path = mount.path
        session = self.sessions.get(path)
        if session is not None:
            server = getattr(session, "server", None)
            if server is not None:
                self._log("Останавливаю %s…" % path)
                try:
                    server.request_stop()
                    return
                except Exception:
                    pass
        self._log("Отмонтирую %s…" % path)
        threading.Thread(target=self._unmount_worker, args=(path,), daemon=True).start()

    def _unmount_worker(self, path: str) -> None:
        error = None
        try:
            unmount(path)
        except Exception as exc:
            error = exc
        self._post(self._unmount_done, path, error)

    def _unmount_done(self, path: str, error: Optional[Exception]) -> None:
        self.sessions.pop(path, None)
        if error is not None:
            self._log("Не удалось отмонтировать %s: %s" % (path, error), error=True)
            try:
                messagebox.showerror(
                    "ramusb — отмонтирование", str(error), parent=self.root
                )
            except tk.TclError:  # pragma: no cover
                pass
        else:
            self._log("Отмонтировано: %s" % path)
        self._refresh_mounts_async()

    # ------------------------------------------------------------------ status
    def _log(self, text: str, error: bool = False) -> None:
        self.status_var.set(text)
        if hasattr(self, "status_line"):
            self.status_line.configure(fg=RED if error else MUTED)
        # The status line is intentionally understated; errors also go to the
        # inline error label/dialog so they are visible near the action.
        if error:
            self.error_label.configure(text=text)
        try:
            self.root.update_idletasks()
        except tk.TclError:  # pragma: no cover
            pass

    # ------------------------------------------------------------------- close
    def _on_close(self) -> None:
        if self.mounting:
            messagebox.showinfo(
                "ramusb",
                "Дождитесь завершения создания диска.",
                parent=self.root,
            )
            return
        if self.sessions:
            if not messagebox.askyesno(
                "ramusb",
                "Активные диски будут отмонтированы. Выйти?",
                parent=self.root,
            ):
                return
        for session in list(self.sessions.values()):
            try:
                if getattr(session, "detached", False):
                    unmount(session.path)
                else:
                    server = getattr(session, "server", None)
                    if server is not None:
                        server.request_stop()
            except Exception:
                pass
        for thread in list(self.serve_threads):
            if thread.is_alive():
                thread.join(timeout=0.7)
        self._alive = False
        try:
            self.root.destroy()
        except tk.TclError:  # pragma: no cover
            pass


def _enable_dpi_awareness() -> None:
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _hide_console() -> None:
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.kernel32.FreeConsole()
    except Exception:  # pragma: no cover
        pass


def _fatal(message: str, quiet: bool = False) -> None:
    try:
        print(message, file=sys.stderr)
    except Exception:  # pragma: no cover - windowed build has no stderr
        pass
    if IS_WINDOWS and not quiet:
        try:
            ctypes.windll.user32.MessageBoxW(None, message, "ramusb", 0x10)
        except Exception:  # pragma: no cover
            pass


def main(hide_console: bool = False) -> int:
    """Launch the GUI; return a process exit code."""
    args = sys.argv[1:]
    if IS_WINDOWS:
        _enable_dpi_awareness()
    if hide_console:
        _hide_console()
    selftest = "--selftest" in args
    try:
        root = tk.Tk()
    except Exception as exc:  # pragma: no cover - no display / broken Tk
        _fatal("Не удалось открыть графический интерфейс: %s" % exc, quiet=selftest)
        return 1
    if selftest:
        try:
            app = App(root)
            root.update_idletasks()
            root.update()
            app._alive = False
        except Exception as exc:  # pragma: no cover - build smoke test
            _fatal("Ошибка графического интерфейса: %s" % exc, quiet=True)
            try:
                root.destroy()
            except tk.TclError:
                pass
            return 1
        root.destroy()
        return 0
    try:
        App(root)
    except Exception as exc:  # pragma: no cover - defensive
        _fatal("Ошибка запуска ramusb: %s" % exc)
        try:
            root.destroy()
        except tk.TclError:
            pass
        return 1
    try:
        root.mainloop()
    except KeyboardInterrupt:  # pragma: no cover
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
