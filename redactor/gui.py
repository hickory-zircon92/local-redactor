"""本地脱敏工作台：无需命令行的 Tkinter 图形界面（严格政府内文模式）。

启动：双击桌面「本地脱敏工作台」快捷方式，或运行 pythonw -m redactor.gui。
界面仅在本机运行，不包含任何网络请求代码。
"""

from __future__ import annotations

import os
import queue
import sys
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .gui_service import (
    PROJECT_ROOT,
    RESTORE_SUFFIXES,
    SCAN_SUFFIXES,
    STRICT_CONFIG,
    TERM_CATEGORIES,
    TERMS_DIR,
    GuiResult,
    InputFile,
    TermCategory,
    count_terms,
    human_size,
    read_term_file,
    redact_files,
    resolve_mapping_path,
    restore_files,
    save_term_file,
    scan_files,
)

FONT = "Microsoft YaHei UI"
BG = "#eef2f7"
CARD = "#ffffff"
BORDER = "#d9e2ee"
SIDEBAR = "#122033"
SIDEBAR_SOFT = "#1b2f49"
TEXT = "#0f172a"
MUTED = "#64748b"
PRIMARY = "#2563eb"
PRIMARY_DARK = "#1d4ed8"
SUCCESS = "#15803d"
WARN = "#b45309"
WARN_BG = "#fff7ed"
WARN_BORDER = "#fdba74"
DANGER = "#b91c1c"


def _format_counts(counts: dict[str, int] | Counter[str]) -> str:
    if not counts:
        return "未命中"
    return "  ".join(f"{name}×{count}" for name, count in sorted(counts.items()))


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


@dataclass
class _QueuedFile:
    item: InputFile
    size: int
    tree_id: str


class RedactorApp(tk.Tk):
    def __init__(self, initial_page: str = "redact") -> None:
        super().__init__()
        self.title("本地脱敏工作台 · 政府内文严格模式")
        self.geometry("1240x900")
        self.minsize(1120, 760)
        self.configure(bg=BG)
        icon = PROJECT_ROOT / "assets" / "app.ico"
        if icon.is_file():
            try:
                self.iconbitmap(default=str(icon))
            except Exception:  # noqa: BLE001
                pass

        self._busy = False
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._file_counter = 0
        self._files: dict[str, _QueuedFile] = {}
        self._restore_counter = 0
        self._restore_files: dict[str, _QueuedFile] = {}
        self._redact_controls: list[Any] = []
        self._restore_controls: list[Any] = []
        self._last_mapping_dir = ""
        self._current_page = "redact"

        stamp = _now_stamp()
        base = Path.home() / "Documents" / "脱敏工作台"
        self.var_output = tk.StringVar(value=str(base / f"脱敏结果_{stamp}"))
        self.var_mapping = tk.StringVar(value=str(base / f"安全映射_{stamp}"))
        self.var_save_mapping = tk.BooleanVar(value=True)
        self.var_auto_open = tk.BooleanVar(value=True)
        self.var_overwrite = tk.BooleanVar(value=False)
        self.var_restore_output = tk.StringVar(value=str(base / f"还原结果_{stamp}"))
        self.var_restore_mapping = tk.StringVar(value="")
        self.var_restore_overwrite = tk.BooleanVar(value=False)
        self.var_restore_auto_open = tk.BooleanVar(value=True)
        self.status_title = tk.StringVar(value="就绪")
        self.status_detail = tk.StringVar(value="请先添加要处理的文件，再点击「扫描预览」或「开始脱敏」。")
        self.restore_status_title = tk.StringVar(value="就绪")
        self.restore_status_detail = tk.StringVar(value="选择脱敏后的文字稿和本地映射表后进行还原。")

        self._style()
        self._build_shell()
        self._build_redact_page()
        self._build_dict_page()
        self._build_restore_page()
        self._build_help_page()
        self._refresh_banner()
        self._show_page(initial_page if initial_page in self.pages else "redact")
        self._toggle_mapping_entry()
        self._append_log("工作台已就绪：严格政府内文模式，全部处理在本机完成，不上传云端。", "muted")
        if sum(count_terms(TERMS_DIR).values()) == 0:
            self._append_log("提醒：单位专属词典目前为空，请先到「单位词典」填写单位名称、简称、人员姓名等。", "warn")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(80, self._poll_events)

    # ------------------------------------------------------------------ 样式与通用控件
    def _style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT, rowheight=32, font=(FONT, 10), borderwidth=0)
        style.map("Treeview", background=[("selected", "#dbeafe")], foreground=[("selected", TEXT)])
        style.configure("Treeview.Heading", background="#f1f5f9", foreground="#475569", font=(FONT, 10, "bold"), relief="flat", padding=(8, 7))
        style.map("Treeview.Heading", background=[("active", "#e2e8f0")])
        style.configure("Work.Horizontal.TProgressbar", troughcolor="#dbe3ee", background=PRIMARY, bordercolor="#dbe3ee", lightcolor=PRIMARY, darkcolor=PRIMARY, thickness=10)
        style.configure("Card.TCheckbutton", background=CARD, foreground=TEXT, font=(FONT, 10), focuscolor=CARD)
        style.map("Card.TCheckbutton", background=[("active", CARD)], foreground=[("disabled", "#94a3b8")])

    def _button(self, parent, text: str, command, kind: str = "primary", *, small: bool = False) -> tk.Button:
        palette = {
            "primary": (PRIMARY, "#ffffff", PRIMARY_DARK, "#ffffff", PRIMARY),
            "secondary": ("#e8eef7", "#1e293b", "#dbe5f1", "#1e293b", "#cbd5e1"),
            "ghost": (parent.cget("bg"), "#2563eb", "#eff6ff", PRIMARY_DARK, "#bfdbfe"),
            "warn": ("#fff1e2", WARN, "#ffe4cc", WARN, WARN_BORDER),
            "success": ("#ecfdf5", SUCCESS, "#dcfce7", SUCCESS, "#86efac"),
        }
        bg, fg, active_bg, active_fg, disabled_bg = palette[kind]
        options = dict(
            text=text,
            command=command,
            font=(FONT, 10 if small else 10, "bold" if kind in {"primary"} else "normal"),
            bg=bg,
            fg=fg,
            activebackground=active_bg,
            activeforeground=active_fg,
            disabledforeground="#94a3b8",
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=12 if small else 18,
            pady=5 if small else 9,
        )
        button = tk.Button(parent, **options)
        if bg == CARD:
            button.configure(highlightbackground=BORDER, highlightthickness=1)

        def on_enter(_event):
            if str(button.cget("state")) != "disabled":
                button.configure(bg=active_bg, fg=active_fg)

        def on_leave(_event):
            if str(button.cget("state")) != "disabled":
                button.configure(bg=bg, fg=fg)

        button.bind("<Enter>", on_enter)
        button.bind("<Leave>", on_leave)
        return button

    def _card(self, parent) -> tk.Frame:
        return tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)

    def _page_header(self, page, title: str, subtitle: str) -> tk.Frame:
        header = tk.Frame(page, bg=BG)
        header.pack(fill="x", padx=28, pady=(14, 9))
        left = tk.Frame(header, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text=title, font=(FONT, 22, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        tk.Label(left, text=subtitle, font=(FONT, 10), bg=BG, fg=MUTED).pack(anchor="w", pady=(4, 0))
        pill = tk.Frame(header, bg="#dcfce7", padx=12, pady=6)
        pill.pack(side="right", anchor="n")
        tk.Label(pill, text="● 完全离线运行", font=(FONT, 9, "bold"), bg="#dcfce7", fg=SUCCESS).pack()
        return header

    # ------------------------------------------------------------------ 外壳与导航
    def _build_shell(self) -> None:
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)
        side = tk.Frame(self, bg=SIDEBAR, width=232)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)

        brand = tk.Frame(side, bg=SIDEBAR)
        brand.pack(fill="x", padx=20, pady=(24, 18))
        logo = tk.Canvas(brand, width=44, height=44, bg=SIDEBAR, highlightthickness=0)
        logo.pack(side="left")
        logo.create_oval(2, 2, 42, 42, fill=PRIMARY, outline="")
        logo.create_text(22, 22, text="脱", fill="white", font=(FONT, 16, "bold"))
        titles = tk.Frame(brand, bg=SIDEBAR)
        titles.pack(side="left", padx=(12, 0))
        tk.Label(titles, text="本地脱敏工作台", font=(FONT, 13, "bold"), bg=SIDEBAR, fg="white").pack(anchor="w")
        tk.Label(titles, text="政府内文 · 严格模式", font=(FONT, 9), bg=SIDEBAR, fg="#93c5fd").pack(anchor="w", pady=(2, 0))
        tk.Frame(side, bg="#24374f", height=1).pack(fill="x", padx=18, pady=(0, 14))
        tk.Label(side, text="工 作 区", font=(FONT, 8), bg=SIDEBAR, fg="#7d93ad").pack(anchor="w", padx=24, pady=(4, 6))

        self._nav_buttons: dict[str, tk.Button] = {}
        for key, label in [("redact", "▣   文档脱敏"), ("dict", "✎   单位词典"), ("restore", "↩   文字稿还原"), ("help", "？   使用说明")]:
            btn = tk.Button(
                side,
                text=label,
                command=lambda k=key: self._show_page(k),
                anchor="w",
                font=(FONT, 11),
                bg=SIDEBAR,
                fg="#cbd5e1",
                activebackground=SIDEBAR_SOFT,
                activeforeground="white",
                relief="flat",
                bd=0,
                highlightthickness=0,
                cursor="hand2",
                padx=26,
                pady=13,
            )
            btn.pack(fill="x", padx=10, pady=3)
            self._nav_buttons[key] = btn

        footer = tk.Frame(side, bg=SIDEBAR)
        footer.pack(side="bottom", fill="x", padx=16, pady=18)
        box = tk.Frame(footer, bg="#182b43", padx=12, pady=10)
        box.pack(fill="x")
        tk.Label(box, text="● 本地离线处理", font=(FONT, 9, "bold"), bg="#182b43", fg="#4ade80").pack(anchor="w")
        tk.Label(box, text="文件不上传，规则与映射均在\n本机。请妥善保管原件与映射表。", font=(FONT, 8), bg="#182b43", fg="#94a3b8", justify="left").pack(anchor="w", pady=(4, 0))
        tk.Label(footer, text=f"v{__version__} · 严格规则 13 项", font=(FONT, 8), bg=SIDEBAR, fg="#64748b").pack(anchor="w", padx=4, pady=(10, 0))

        self.main = tk.Frame(self, bg=BG)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.grid_rowconfigure(0, weight=1)
        self.main.grid_columnconfigure(0, weight=1)
        self.pages: dict[str, tk.Frame] = {}
        for key in ("redact", "dict", "restore", "help"):
            page = tk.Frame(self.main, bg=BG)
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = page

    def _show_page(self, key: str) -> None:
        if self._current_page == "dict" and key != "dict" and getattr(self, "_dict_dirty", False):
            if not self._save_dict(silent=True):
                return
        self._current_page = key
        self.pages[key].tkraise()
        for name, button in self._nav_buttons.items():
            if name == key:
                button.configure(bg=PRIMARY, fg="white", font=(FONT, 11, "bold"))
            else:
                button.configure(bg=SIDEBAR, fg="#cbd5e1", font=(FONT, 11))
        if key == "redact":
            self._refresh_banner()

    # ------------------------------------------------------------------ 脱敏首页
    def _build_redact_page(self) -> None:
        page = self.pages["redact"]
        self._page_header(page, "文档脱敏", "面向政府机关内文的严格模式：直接标识、间接线索与视觉标识一起处理，保留文字排版。")
        self.banner = tk.Frame(page, bg=WARN_BG, highlightbackground=WARN_BORDER, highlightthickness=1)
        self.banner.pack(fill="x", padx=28, pady=(0, 9))

        card = self._card(page)
        card.pack(fill="both", expand=True, padx=28, pady=(0, 8))
        top = tk.Frame(card, bg=CARD)
        top.pack(fill="x", padx=18, pady=(10, 6))
        tk.Label(top, text="① 选择要处理的文件", font=(FONT, 12, "bold"), bg=CARD, fg=TEXT).pack(side="left")
        self.btn_clear = self._button(top, "清空", self._clear_files, "secondary", small=True)
        self.btn_clear.pack(side="right", padx=(6, 0))
        self.btn_remove = self._button(top, "移除选中", self._remove_selected_files, "secondary", small=True)
        self.btn_remove.pack(side="right", padx=(6, 0))
        self.btn_add_folder = self._button(top, "＋ 添加文件夹", self._add_folder, "secondary", small=True)
        self.btn_add_folder.pack(side="right", padx=(6, 0))
        self.btn_add_files = self._button(top, "＋ 添加文件", self._add_files, "secondary", small=True)
        self.btn_add_files.pack(side="right", padx=(6, 0))
        self._redact_controls.extend([self.btn_add_files, self.btn_add_folder, self.btn_remove, self.btn_clear])

        tree_wrap = tk.Frame(card, bg=CARD)
        tree_wrap.pack(fill="both", expand=True, padx=18)
        columns = ("name", "type", "size", "state", "hits")
        self.file_tree = ttk.Treeview(tree_wrap, columns=columns, show="headings", height=4, selectmode="extended")
        for column, label, width, anchor, stretch in [
            ("name", "文件名", 278, "w", True),
            ("type", "格式", 66, "center", False),
            ("size", "大小", 84, "e", False),
            ("state", "处理状态", 132, "center", False),
            ("hits", "识别 / 替换结果", 300, "w", True),
        ]:
            self.file_tree.heading(column, text=label)
            self.file_tree.column(column, width=width, minwidth=60, anchor=anchor, stretch=stretch)
        scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.file_tree.yview)
        self.file_tree.configure(yscrollcommand=scroll.set)
        self.file_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.file_tree.tag_configure("ok", foreground=SUCCESS)
        self.file_tree.tag_configure("error", foreground=DANGER)
        self.file_tree.tag_configure("busy", foreground=PRIMARY)
        self.file_tree.tag_configure("warn", foreground=WARN)
        self.file_tree.tag_configure("idle", foreground="#475569")
        self.file_empty_label = tk.Label(tree_wrap, text="尚未添加文件。支持 Word（.docx/.doc/.wps）、PDF、Excel（.xlsx/.xlsm）、PPT、文本及常见图片。", font=(FONT, 10), bg=CARD, fg="#94a3b8")
        self._file_hint_visible = False
        self.file_count_label = tk.Label(card, text="已添加 0 个文件", font=(FONT, 9), bg=CARD, fg=MUTED)
        self.file_count_label.pack(anchor="w", padx=18, pady=(4, 4))

        self.log_text = tk.Text(card, height=3, bg="#f8fafc", fg="#334155", relief="flat", bd=0, font=(FONT, 9), wrap="word", padx=12, pady=6, highlightbackground=BORDER, highlightthickness=1, state="disabled")
        self.log_text.pack(fill="x", padx=18, pady=(0, 10))
        self.log_text.tag_configure("error", foreground=DANGER)
        self.log_text.tag_configure("ok", foreground=SUCCESS)
        self.log_text.tag_configure("warn", foreground=WARN)
        self.log_text.tag_configure("muted", foreground=MUTED)

        settings = self._card(page)
        settings.pack(fill="x", padx=28, pady=(0, 8))
        tk.Label(settings, text="② 输出与安全设置", font=(FONT, 12, "bold"), bg=CARD, fg=TEXT).pack(anchor="w", padx=18, pady=(9, 5))
        rows = tk.Frame(settings, bg=CARD)
        rows.pack(fill="x", padx=18)
        rows.grid_columnconfigure(1, weight=1)
        tk.Label(rows, text="输出文件夹", font=(FONT, 10), bg=CARD, fg=TEXT, width=12, anchor="w").grid(row=0, column=0, pady=3, sticky="w")
        self.output_entry = tk.Entry(rows, textvariable=self.var_output, font=(FONT, 10), bg="#f8fafc", fg=TEXT, readonlybackground="#f8fafc", relief="flat", highlightbackground=BORDER, highlightthickness=1, insertbackground=TEXT)
        self.output_entry.configure(state="readonly")
        self.output_entry.grid(row=0, column=1, sticky="ew", ipady=6, padx=(6, 8))
        self.btn_output_dir = self._button(rows, "更改…", self._choose_output_dir, "secondary", small=True)
        self.btn_output_dir.grid(row=0, column=2)

        self.chk_mapping = ttk.Checkbutton(rows, text="同时保存可还原对照表（映射文件）", variable=self.var_save_mapping, style="Card.TCheckbutton", command=self._toggle_mapping_entry)
        self.chk_mapping.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 1))
        mapping_row = tk.Frame(rows, bg=CARD)
        mapping_row.grid(row=2, column=0, columnspan=3, sticky="ew")
        mapping_row.grid_columnconfigure(1, weight=1)
        tk.Label(mapping_row, text="对照表目录", font=(FONT, 10), bg=CARD, fg=TEXT, width=12, anchor="w").grid(row=0, column=0, pady=3, sticky="w")
        self.mapping_entry = tk.Entry(mapping_row, textvariable=self.var_mapping, font=(FONT, 10), bg="#f8fafc", fg=TEXT, disabledbackground="#f1f5f9", disabledforeground="#94a3b8", relief="flat", highlightbackground=BORDER, highlightthickness=1, insertbackground=TEXT)
        self.mapping_entry.grid(row=0, column=1, sticky="ew", ipady=6, padx=(6, 8))
        self.btn_mapping_dir = self._button(mapping_row, "更改…", self._choose_mapping_dir, "secondary", small=True)
        self.btn_mapping_dir.grid(row=0, column=2)
        self._redact_controls.extend([self.btn_output_dir, self.btn_mapping_dir])
        tk.Label(settings, text="⚠ 对照表含原始敏感信息，只用于本地还原；请与脱敏稿分开保管，绝不能随脱敏稿外发。", font=(FONT, 9), bg=CARD, fg=WARN).pack(anchor="w", padx=18, pady=(1, 1))
        opts = tk.Frame(settings, bg=CARD)
        opts.pack(fill="x", padx=18, pady=(0, 8))
        self.chk_overwrite = ttk.Checkbutton(opts, text="允许覆盖输出目录中已有同名文件", variable=self.var_overwrite, style="Card.TCheckbutton")
        self.chk_overwrite.pack(side="left", padx=(0, 22))
        self.chk_auto_open = ttk.Checkbutton(opts, text="成功后自动打开输出文件夹", variable=self.var_auto_open, style="Card.TCheckbutton")
        self.chk_auto_open.pack(side="left")

        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", padx=28, pady=(0, 12))
        left = tk.Frame(bar, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, textvariable=self.status_title, font=(FONT, 11, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        tk.Label(left, textvariable=self.status_detail, font=(FONT, 9), bg=BG, fg=MUTED, anchor="w").pack(anchor="w", fill="x", pady=(2, 5))
        self.progress = ttk.Progressbar(left, style="Work.Horizontal.TProgressbar", mode="determinate", maximum=1)
        self.progress.pack(anchor="w", fill="x", padx=(0, 24))
        self.btn_redact = self._button(bar, "开始脱敏  →", self._start_redact, "primary")
        self.btn_redact.pack(side="right", padx=(10, 0))
        self.btn_scan = self._button(bar, "扫描预览（不改文件）", self._start_scan, "secondary")
        self.btn_scan.pack(side="right")
        self._redact_controls.extend([self.btn_scan, self.btn_redact])

    def _refresh_banner(self) -> None:
        if not hasattr(self, "banner"):
            return
        for child in self.banner.winfo_children():
            child.destroy()
        counts = count_terms(TERMS_DIR)
        total = sum(counts.values())
        if total == 0:
            self.banner.configure(bg=WARN_BG, highlightbackground=WARN_BORDER)
            tk.Label(self.banner, text="⚠", font=(FONT, 17, "bold"), bg=WARN_BG, fg="#ea580c").pack(side="left", padx=(16, 10), pady=12)
            text = tk.Frame(self.banner, bg=WARN_BG)
            text.pack(side="left", fill="x", expand=True, pady=10)
            tk.Label(text, text="尚未填写单位专属词典", font=(FONT, 11, "bold"), bg=WARN_BG, fg="#9a3412").pack(anchor="w")
            tk.Label(text, text="当前 7 个词典均为 0 条：单位名称、人员姓名、项目名称等不会自动识别，脱敏稿仍可能保留可关联信息。", font=(FONT, 9), bg=WARN_BG, fg="#9a3412").pack(anchor="w", pady=(2, 0))
            self._button(self.banner, "去填写词典 →", lambda: self._show_page("dict"), "warn", small=True).pack(side="right", padx=16)
        else:
            self.banner.configure(bg="#ecfdf5", highlightbackground="#86efac")
            tk.Label(self.banner, text="✓", font=(FONT, 15, "bold"), bg="#ecfdf5", fg=SUCCESS).pack(side="left", padx=(16, 10), pady=12)
            text = tk.Frame(self.banner, bg="#ecfdf5")
            text.pack(side="left", fill="x", expand=True, pady=10)
            tk.Label(text, text=f"单位专属词典已生效：共 {total} 条", font=(FONT, 11, "bold"), bg="#ecfdf5", fg="#166534").pack(anchor="w")
            detail = "  ·  ".join(f"{category.title} {counts[category.file]}" for category in TERM_CATEGORIES if counts[category.file] > 0)
            tk.Label(text, text=detail, font=(FONT, 9), bg="#ecfdf5", fg="#166534").pack(anchor="w", pady=(2, 0))
            self._button(self.banner, "管理词典", lambda: self._show_page("dict"), "success", small=True).pack(side="right", padx=16)
        self._update_file_hint()

    def _toggle_mapping_entry(self) -> None:
        enabled = bool(self.var_save_mapping.get()) and not self._busy
        state = "normal" if enabled else "disabled"
        self.mapping_entry.configure(state=state)
        self.btn_mapping_dir.configure(state="normal" if enabled else "disabled")

    def _choose_output_dir(self) -> None:
        initial = Path(self.var_output.get()).expanduser().parent
        initial.mkdir(parents=True, exist_ok=True)
        chosen = filedialog.askdirectory(title="选择脱敏结果输出文件夹", initialdir=str(initial), mustexist=False)
        if chosen:
            self.var_output.set(chosen)

    def _choose_mapping_dir(self) -> None:
        initial = Path(self.var_mapping.get()).expanduser().parent
        initial.mkdir(parents=True, exist_ok=True)
        chosen = filedialog.askdirectory(title="选择对照表保存目录（请勿放在脱敏结果内）", initialdir=str(initial), mustexist=False)
        if chosen:
            self.var_mapping.set(chosen)

    # ------------------------------------------------------------------ 文件队列
    def _update_file_hint(self) -> None:
        count = len(self._files)
        total = sum(entry.size for entry in self._files.values())
        self.file_count_label.configure(text=f"已添加 {count} 个文件" + (f" · 合计 {human_size(total)}" if count else ""))
        if count == 0:
            self.file_empty_label.place(relx=0.5, rely=0.56, anchor="center")
            self._file_hint_visible = True
        elif getattr(self, "_file_hint_visible", False):
            self.file_empty_label.place_forget()
            self._file_hint_visible = False

    def _append_file(self, path: Path, relative_dir: Path, skipped: list[str]) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            skipped.append(path.name)
            return
        if path.name.startswith("~$") or path.suffix.lower() not in SCAN_SUFFIXES:
            skipped.append(path.name)
            return
        if any(entry.item.path == resolved for entry in self._files.values()):
            return
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        self._file_counter += 1
        iid = f"file_{self._file_counter}"
        entry = _QueuedFile(InputFile(resolved, relative_dir), size, iid)
        self._files[iid] = entry
        self.file_tree.insert("", "end", iid=iid, values=(path.name, path.suffix.lower().lstrip(".").upper() or "无扩展名", human_size(size), "待扫描", "—"), tags=("idle",))

    def _add_files(self) -> None:
        paths = filedialog.askopenfilenames(title="选择要脱敏的文件（可多选）", filetypes=[("支持的文档", "*.docx *.doc *.wps *.pdf *.xlsx *.xlsm *.pptx *.txt *.md *.csv *.json *.xml *.html *.log *.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff"), ("所有文件", "*.*")])
        if not paths:
            return
        skipped: list[str] = []
        for raw in paths:
            self._append_file(Path(raw), Path("."), skipped)
        self._update_file_hint()
        if skipped:
            messagebox.showinfo("部分文件未添加", "以下文件格式暂不支持或为临时文件，已跳过：\n\n" + "\n".join(skipped[:12]) + ("\n…" if len(skipped) > 12 else ""), parent=self)

    def _add_folder(self) -> None:
        chosen = filedialog.askdirectory(title="选择要批量脱敏的文件夹", mustexist=True)
        if not chosen:
            return
        root = Path(chosen)
        skipped: list[str] = []
        added_before = len(self._files)
        for candidate in sorted(root.rglob("*"), key=lambda p: str(p).lower()):
            if not candidate.is_file():
                continue
            relative = candidate.relative_to(root)
            self._append_file(candidate, Path(root.name) / relative.parent, skipped)
        self._update_file_hint()
        added = len(self._files) - added_before
        if added == 0:
            messagebox.showinfo("未找到可处理文件", "所选文件夹内没有本工作台支持的文档格式。", parent=self)

    def _remove_selected_files(self) -> None:
        selected = list(self.file_tree.selection())
        if not selected:
            return
        for iid in selected:
            self._files.pop(iid, None)
            self.file_tree.delete(iid)
        self._update_file_hint()

    def _clear_files(self) -> None:
        for iid in list(self._files):
            self.file_tree.delete(iid)
        self._files.clear()
        self.progress.configure(value=0, maximum=1)
        self._update_file_hint()
        self.status_title.set("就绪")
        self.status_detail.set("文件列表已清空。")

    # ------------------------------------------------------------------ 日志与后台任务
    def _append_log(self, text: str, tag: str = "") -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n", (tag,) if tag else ())
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in self._redact_controls:
            try:
                widget.configure(state="disabled" if busy else "normal")
            except tk.TclError:
                pass
        for widget in self._restore_controls:
            try:
                widget.configure(state="disabled" if busy else "normal")
            except tk.TclError:
                pass
        for widget in (self.chk_mapping, self.chk_overwrite, self.chk_auto_open, self.chk_restore_overwrite, self.chk_restore_auto_open):
            try:
                widget.configure(state="disabled" if busy else "normal")
            except tk.TclError:
                pass
        self._toggle_mapping_entry()
        self._toggle_restore_mapping_entry()

    @staticmethod
    def _worker_items(entries: dict[str, _QueuedFile]) -> list[InputFile]:
        return [entry.item for entry in entries.values()]

    def _start_scan(self) -> None:
        if self._busy:
            return
        if not self._files:
            messagebox.showwarning("还没有文件", "请先点击「添加文件」或「添加文件夹」。", parent=self)
            return
        self._set_busy(True)
        items = self._worker_items(self._files)
        total = len(items)
        self.progress.configure(maximum=max(total, 1), value=0)
        self.status_title.set("正在扫描预览…")
        self.status_detail.set(f"共 {total} 个文件；扫描只统计命中数量，不修改文件、不显示原文。")
        self._append_log(f"开始扫描 {total} 个文件（只读，不保存原文）…", "muted")
        for iid in self._files:
            self.file_tree.set(iid, "state", "等待扫描")
            self.file_tree.set(iid, "hits", "—")
            self.file_tree.item(iid, tags=("idle",))

        def on_start(index: int, count: int, item: InputFile) -> None:
            self._events.put(("scan_start", (index, count, item.path)))

        def on_done(index: int, count: int, item: InputFile, result: GuiResult) -> None:
            self._events.put(("scan_done", (index, count, item.path, result)))

        def run() -> None:
            try:
                results = scan_files(items, STRICT_CONFIG, on_start, on_done)
                self._events.put(("scan_finished", results))
            except Exception as exc:  # noqa: BLE001
                self._events.put(("fatal", ("scan", f"{type(exc).__name__}: {exc}")))

        threading.Thread(target=run, daemon=True, name="redactor-scan").start()

    def _start_redact(self) -> None:
        if self._busy:
            return
        if not self._files:
            messagebox.showwarning("还没有文件", "请先点击「添加文件」或「添加文件夹」。", parent=self)
            return
        counts = count_terms(TERMS_DIR)
        if sum(counts.values()) == 0:
            proceed = messagebox.askyesno(
                "单位专属词典为空",
                "当前 7 个词典都是 0 条。\n\n现在脱敏只能处理电话、证件、日期、金额、数字等格式，不能识别你们单位的名称、简称、人员姓名和项目名称。\n\n建议先到「单位词典」填写并保存。仍要继续吗？",
                icon="warning",
                default=messagebox.NO,
                parent=self,
            )
            if not proceed:
                self._show_page("dict")
                return
        output_root = Path(self.var_output.get().strip()).expanduser()
        if not str(output_root).strip():
            messagebox.showwarning("输出目录为空", "请先选择输出文件夹。", parent=self)
            return
        mapping_dir = Path(self.var_mapping.get().strip()).expanduser() if self.var_save_mapping.get() else None
        if mapping_dir is not None:
            if not str(mapping_dir).strip():
                messagebox.showwarning("对照表目录为空", "请选择对照表保存目录，或取消勾选保存对照表。", parent=self)
                return
            try:
                if mapping_dir.resolve() == output_root.resolve() or output_root.resolve() in mapping_dir.resolve().parents:
                    messagebox.showwarning("安全提醒", "对照表目录不要放在脱敏输出目录内部，请分开存放。", parent=self)
                    return
            except OSError:
                pass
        items = self._worker_items(self._files)
        total = len(items)
        overwrite = bool(self.var_overwrite.get())
        self._set_busy(True)
        self.progress.configure(maximum=max(total, 1), value=0)
        self.status_title.set("正在脱敏处理…")
        self.status_detail.set(f"共 {total} 个文件。Word 通常较快；扫描 PDF、图片 OCR 或旧版 WPS 转换可能需要更长时间，请稍候。")
        self._append_log(f"开始脱敏 {total} 个文件" + ("（允许覆盖已有输出）" if overwrite else "") + "…", "muted")
        for iid in self._files:
            self.file_tree.set(iid, "state", "等待处理")
            self.file_tree.set(iid, "hits", "—")
            self.file_tree.item(iid, tags=("idle",))

        def on_start(index: int, count: int, item: InputFile) -> None:
            self._events.put(("redact_start", (index, count, item.path)))

        def on_done(index: int, count: int, item: InputFile, result: GuiResult) -> None:
            self._events.put(("redact_done", (index, count, item.path, result)))

        def run() -> None:
            try:
                results = redact_files(items, STRICT_CONFIG, output_root, mapping_dir, overwrite, on_start, on_done)
                self._events.put(("redact_finished", results))
            except Exception as exc:  # noqa: BLE001
                self._events.put(("fatal", ("redact", f"{type(exc).__name__}: {exc}")))

        threading.Thread(target=run, daemon=True, name="redactor-run").start()

    def _find_iid(self, mapping: dict[str, _QueuedFile], path: Path) -> str | None:
        for iid, entry in mapping.items():
            if entry.item.path == path:
                return iid
        return None

    # ------------------------------------------------------------------ 事件循环
    def _poll_events(self) -> None:
        try:
            while True:
                kind, payload = self._events.get_nowait()
                self._handle_event(kind, payload)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(80, self._poll_events)

    def _handle_event(self, kind: str, payload: Any) -> None:
        if kind == "scan_start":
            index, total, path = payload
            iid = self._find_iid(self._files, path)
            if iid:
                self.file_tree.set(iid, "state", "正在扫描…")
                self.file_tree.item(iid, tags=("busy",))
            self.status_title.set(f"正在扫描预览  {index} / {total}")
            self.status_detail.set(f"正在只读扫描：{path.name}")
            self.progress.configure(value=index - 1)
        elif kind == "scan_done":
            index, total, path, result = payload
            iid = self._find_iid(self._files, path)
            self._apply_result_row(self.file_tree, iid, result, "scan")
            self._log_result(result, "scan")
            self.progress.configure(value=index)
        elif kind == "redact_start":
            index, total, path = payload
            iid = self._find_iid(self._files, path)
            suffix = path.suffix.lower()
            label = "正在 OCR 识别并重建…" if suffix in {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"} else ("正在转换旧版文档…" if suffix in {".doc", ".wps"} else "正在脱敏…")
            if iid:
                self.file_tree.set(iid, "state", label)
                self.file_tree.item(iid, tags=("busy",))
            self.status_title.set(f"正在脱敏处理  {index} / {total}")
            self.status_detail.set(f"正在处理：{path.name}（{label.strip('…')}）")
            self.progress.configure(value=index - 1)
        elif kind == "redact_done":
            index, total, path, result = payload
            iid = self._find_iid(self._files, path)
            self._apply_result_row(self.file_tree, iid, result, "redact")
            self._log_result(result, "redact")
            self.progress.configure(value=index)
        elif kind == "restore_start":
            index, total, path = payload
            iid = self._find_iid(self._restore_files, path)
            if iid:
                self.restore_tree.set(iid, "state", "正在还原…")
                self.restore_tree.item(iid, tags=("busy",))
            self.restore_status_title.set(f"正在还原  {index} / {total}")
            self.restore_status_detail.set(f"正在处理：{path.name}")
            self.restore_progress.configure(value=index - 1)
        elif kind == "restore_done":
            index, total, path, result = payload
            iid = self._find_iid(self._restore_files, path)
            self._apply_result_row(self.restore_tree, iid, result, "restore")
            self._log_restore_result(result)
            self.restore_progress.configure(value=index)
        elif kind == "scan_finished":
            self._finish_scan(payload)
        elif kind == "redact_finished":
            self._finish_redact(payload)
        elif kind == "restore_finished":
            self._finish_restore(payload)
        elif kind == "fatal":
            mode, message = payload
            self._set_busy(False)
            title = "还原启动失败" if mode == "restore" else "任务启动失败"
            self._append_log(f"[错误] {message}", "error")
            if mode == "restore":
                self.restore_status_title.set("启动失败")
                self.restore_status_detail.set(message)
            else:
                self.status_title.set("任务启动失败")
                self.status_detail.set(message)
            messagebox.showerror(title, message, parent=self)

    def _apply_result_row(self, tree: ttk.Treeview, iid: str | None, result: GuiResult, mode: str) -> None:
        if not iid or not tree.exists(iid):
            return
        if result.status == "ok":
            summary = _format_counts(result.counts)
            if mode == "scan":
                tree.set(iid, "state", "✓ 扫描完成")
                tree.item(iid, tags=("ok",) if result.counts else ("warn",))
            elif mode == "restore":
                tree.set(iid, "state", "✓ 已还原")
                tree.item(iid, tags=("ok",))
            else:
                tree.set(iid, "state", "✓ 已脱敏")
                tree.item(iid, tags=("ok",))
            tree.set(iid, "hits", summary)
        elif result.status == "skipped_exists":
            tree.set(iid, "state", "已跳过（已存在）")
            tree.set(iid, "hits", "目标文件已存在；请更换输出目录或勾选允许覆盖")
            tree.item(iid, tags=("warn",))
        else:
            tree.set(iid, "state", "✕ 失败")
            tree.set(iid, "hits", result.error or "处理失败")
            tree.item(iid, tags=("error",))

    def _log_result(self, result: GuiResult, mode: str) -> None:
        name = result.source.name
        if result.status == "ok":
            if mode == "scan":
                self._append_log(f"[扫描] {name}：{_format_counts(result.counts)}", "ok")
            else:
                relative = result.output.name if result.output else ""
                self._append_log(f"[完成] {name} → {relative}：{_format_counts(result.counts)}", "ok")
            for warning in result.warnings:
                self._append_log(f"    注意：{warning}", "warn")
        elif result.status == "skipped_exists":
            self._append_log(f"[跳过] {name}：输出文件已存在", "warn")
        else:
            self._append_log(f"[失败] {name}：{result.error}", "error")

    def _finish_scan(self, results: list[GuiResult]) -> None:
        self._set_busy(False)
        ok = [r for r in results if r.status == "ok"]
        failed = [r for r in results if r.status != "ok"]
        totals: Counter[str] = Counter()
        for result in ok:
            totals.update(result.counts)
        hits = sum(totals.values())
        self.status_title.set("扫描完成")
        self.status_detail.set(f"成功 {len(ok)} 个，失败 {len(failed)} 个；共发现 {hits} 处候选敏感项。扫描不等于已脱敏。")
        self._append_log(f"扫描结束：成功 {len(ok)} 个、失败 {len(failed)} 个，候选命中共 {hits} 处。", "muted")
        if failed:
            messagebox.showwarning("扫描完成（有文件失败）", f"成功：{len(ok)} 个\n失败：{len(failed)} 个\n候选命中：{hits} 处\n\n失败原因已显示在列表与处理记录中。", parent=self)
        elif hits == 0:
            messagebox.showwarning("扫描完成：没有命中", "没有发现任何命中项。\n\n这可能表示文件确实不含规则覆盖的信息，也可能是词典尚未填写或文件为无法识别的扫描图片。请不要把“0 命中”直接当成安全。", parent=self)
        else:
            detail = _format_counts(totals)
            messagebox.showinfo("扫描完成", f"共扫描 {len(ok)} 个文件，发现 {hits} 处候选敏感项：\n\n{detail}\n\n扫描只做统计，不会修改文件。确认命中合理后，请点击「开始脱敏」。", parent=self)

    def _finish_redact(self, results: list[GuiResult]) -> None:
        self._set_busy(False)
        ok = [r for r in results if r.status == "ok"]
        skipped = [r for r in results if r.status == "skipped_exists"]
        failed = [r for r in results if r.status == "error"]
        totals: Counter[str] = Counter()
        for result in ok:
            totals.update(result.counts)
        output_root = Path(self.var_output.get().strip()).expanduser()
        mapping_dir = Path(self.var_mapping.get().strip()).expanduser() if self.var_save_mapping.get() else None
        self.status_title.set("脱敏完成" if ok else "脱敏未完成")
        self.status_detail.set(f"成功 {len(ok)} 个，跳过 {len(skipped)} 个，失败 {len(failed)} 个；共替换 {sum(totals.values())} 处。请人工复核脱敏稿。")
        self._append_log(f"脱敏结束：成功 {len(ok)} 个、跳过 {len(skipped)} 个、失败 {len(failed)} 个，共替换 {sum(totals.values())} 处。", "muted")
        if ok and mapping_dir is not None:
            self._last_mapping_dir = str(mapping_dir)
            self.var_restore_mapping.set(str(mapping_dir / "mapping.json"))
        if ok and bool(self.var_auto_open.get()):
            try:
                output_root.mkdir(parents=True, exist_ok=True)
                os.startfile(str(output_root))  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        lines = [f"成功：{len(ok)} 个", f"跳过：{len(skipped)} 个", f"失败：{len(failed)} 个", f"共替换：{sum(totals.values())} 处"]
        if totals:
            lines.append("")
            lines.append(_format_counts(totals))
        lines.append("")
        lines.append(f"输出目录：\n{output_root}")
        if ok and mapping_dir is not None:
            lines.append("")
            lines.append(f"对照表目录：\n{mapping_dir}")
            lines.append("⚠ 对照表含原始敏感信息，请单独保管，不要外发。")
        lines.append("")
        lines.append("请打开输出文件逐份人工复核，重点检查单位名称/简称、图片印章、PDF 与扫描件重建效果。")
        if failed:
            lines.append("")
            lines.append("有文件失败，详情见「处理记录」；常见原因：文件加密损坏、旧版 WPS 转换失败、扫描/OCR 异常。")
            messagebox.showwarning("脱敏完成（部分失败）", "\n".join(lines), parent=self)
        elif ok:
            messagebox.showinfo("脱敏完成", "\n".join(lines), parent=self)
        else:
            messagebox.showwarning("没有生成脱敏文件", "\n".join(lines), parent=self)
        if ok:
            stamp = _now_stamp()
            base = Path.home() / "Documents" / "脱敏工作台"
            self.var_output.set(str(base / f"脱敏结果_{stamp}"))
            self.var_mapping.set(str(base / f"安全映射_{stamp}"))
            self.progress.configure(value=0, maximum=1)

    # ------------------------------------------------------------------ 单位词典页
    def _build_dict_page(self) -> None:
        page = self.pages["dict"]
        self._page_header(page, "单位专属词典", "把与你单位有关的一切名称、简称、人员、项目写在这里。每行一个词条；# 开头为注释，不会生效。")
        body = tk.Frame(page, bg=BG)
        body.pack(fill="both", expand=True, padx=28, pady=(0, 18))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        left = self._card(body)
        left.configure(width=270)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.grid_propagate(False)
        tk.Label(left, text="词典类别", font=(FONT, 11, "bold"), bg=CARD, fg=TEXT).pack(anchor="w", padx=16, pady=(14, 2))
        tk.Label(left, text="点击类别即可编辑，保存后立即生效", font=(FONT, 9), bg=CARD, fg=MUTED).pack(anchor="w", padx=16, pady=(0, 8))
        self._dict_counts = count_terms(TERMS_DIR)
        self._dict_rows: dict[str, dict[str, Any]] = {}
        for category in TERM_CATEGORIES:
            row = tk.Frame(left, bg=CARD, cursor="hand2")
            row.pack(fill="x", padx=8, pady=2)
            title = tk.Label(row, text=category.title, font=(FONT, 10, "bold"), bg=CARD, fg=TEXT, cursor="hand2")
            title.pack(anchor="w", padx=10, pady=(7, 0))
            sub = tk.Label(row, text=category.subtitle, font=(FONT, 8), bg=CARD, fg=MUTED, cursor="hand2")
            sub.pack(anchor="w", padx=10, pady=(0, 7))
            badge = tk.Label(row, text="0", font=(FONT, 9, "bold"), bg="#fee2e2", fg=DANGER, padx=8, pady=1)
            badge.place(relx=1.0, x=-10, rely=0.5, anchor="e")
            for widget in (row, title, sub, badge):
                widget.bind("<Button-1>", lambda _event, c=category: self._select_category(c))
            self._dict_rows[category.file] = {"row": row, "title": title, "sub": sub, "badge": badge}
        self._update_dict_badges()
        tip = tk.Frame(left, bg="#eff6ff", padx=12, pady=10)
        tip.pack(side="bottom", fill="x", padx=12, pady=12)
        tk.Label(tip, text="为什么必须填写？", font=(FONT, 9, "bold"), bg="#eff6ff", fg="#1d4ed8").pack(anchor="w")
        tk.Label(tip, text="中文单位简称、人名、项目名没有固定格式，正则无法可靠猜出。词典越完整，漏脱敏越少。", font=(FONT, 8), bg="#eff6ff", fg="#1e40af", justify="left", wraplength=222).pack(anchor="w", pady=(4, 0))

        right = self._card(body)
        right.grid(row=0, column=1, sticky="nsew")
        head = tk.Frame(right, bg=CARD)
        head.pack(fill="x", padx=18, pady=(14, 4))
        self.dict_title = tk.Label(head, text="", font=(FONT, 16, "bold"), bg=CARD, fg=TEXT)
        self.dict_title.pack(side="left")
        self.dict_file_label = tk.Label(head, text="", font=(FONT, 9), bg=CARD, fg=MUTED)
        self.dict_file_label.pack(side="right", anchor="s", pady=(0, 3))
        self.dict_desc = tk.Label(right, text="", font=(FONT, 10), bg=CARD, fg="#475569", justify="left", anchor="w")
        self.dict_desc.pack(fill="x", padx=18, pady=(0, 8))
        text_wrap = tk.Frame(right, bg=CARD)
        text_wrap.pack(fill="both", expand=True, padx=18)
        self.dict_editor = tk.Text(text_wrap, height=10, bg="#fbfdff", fg=TEXT, insertbackground=TEXT, selectbackground="#bfdbfe", selectforeground=TEXT, font=(FONT, 11), padx=14, pady=12, wrap="word", undo=True, relief="flat", highlightbackground=BORDER, highlightthickness=1, spacing1=3, spacing2=3)
        ds = ttk.Scrollbar(text_wrap, orient="vertical", command=self.dict_editor.yview)
        self.dict_editor.configure(yscrollcommand=ds.set)
        self.dict_editor.pack(side="left", fill="both", expand=True)
        ds.pack(side="right", fill="y")
        self.dict_editor.bind("<<Modified>>", self._on_dict_modified)
        foot = tk.Frame(right, bg=CARD)
        foot.pack(fill="x", padx=18, pady=12)
        self.dict_status = tk.Label(foot, text="", font=(FONT, 9), bg=CARD, fg=MUTED)
        self.dict_status.pack(side="left")
        self._button(foot, "保存此词典", lambda: self._save_dict(silent=False), "primary", small=True).pack(side="right")
        self._button(foot, "撤销未保存修改", self._revert_dict, "secondary", small=True).pack(side="right", padx=(0, 8))
        self._dict_current: TermCategory | None = None
        self._dict_dirty = False
        self._dict_loading = False
        self._select_category(TERM_CATEGORIES[0])

    def _update_dict_badges(self) -> None:
        for category in TERM_CATEGORIES:
            count = self._dict_counts.get(category.file, 0)
            badge = self._dict_rows[category.file]["badge"]
            badge.configure(text=str(count), bg="#dcfce7" if count else "#fee2e2", fg=SUCCESS if count else DANGER)

    def _paint_dict_rows(self) -> None:
        selected = self._dict_current.file if self._dict_current else None
        for category in TERM_CATEGORIES:
            widgets = self._dict_rows[category.file]
            active = category.file == selected
            bg = "#eff6ff" if active else CARD
            widgets["row"].configure(bg=bg)
            widgets["title"].configure(bg=bg, fg=PRIMARY_DARK if active else TEXT)
            widgets["sub"].configure(bg=bg)

    def _select_category(self, category: TermCategory) -> None:
        if self._dict_current is not None and category.file == self._dict_current.file:
            self._paint_dict_rows()
            return
        if self._dict_current is not None and self._dict_dirty:
            if not self._save_dict(silent=True):
                return
        self._dict_current = category
        self._dict_loading = True
        self.dict_editor.delete("1.0", "end")
        self.dict_editor.insert("1.0", read_term_file(TERMS_DIR, category.file))
        self.dict_editor.edit_reset()
        self.dict_editor.edit_modified(False)
        self._dict_loading = False
        self._dict_dirty = False
        self.dict_title.configure(text=category.title)
        self.dict_file_label.configure(text=f"rules/terms/{category.file}")
        self.dict_desc.configure(text=f"{category.subtitle}。每行一个词条；以 # 开头的行是注释示例，不会生效。保存后立即用于下一次扫描/脱敏。")
        self._update_dict_status()
        self._paint_dict_rows()

    def _on_dict_modified(self, _event=None) -> None:
        if self._dict_loading:
            return
        if self.dict_editor.edit_modified():
            self._dict_dirty = True
            if self._dict_current:
                self.dict_status.configure(text="● 有未保存修改，保存后才会生效", fg=WARN)
            self.dict_editor.edit_modified(False)

    def _update_dict_status(self) -> None:
        if not self._dict_current:
            return
        count = self._dict_counts.get(self._dict_current.file, 0)
        if self._dict_dirty:
            self.dict_status.configure(text="● 有未保存修改，保存后才会生效", fg=WARN)
        elif count:
            self.dict_status.configure(text=f"✓ 当前生效 {count} 条词条", fg=SUCCESS)
        else:
            self.dict_status.configure(text="⚠ 当前生效 0 条：请在本页末尾直接输入真实词条（行首不要加 #）", fg=DANGER)

    def _save_dict(self, *, silent: bool) -> bool:
        if not self._dict_current:
            return True
        content = self.dict_editor.get("1.0", "end-1c")
        try:
            count = save_term_file(TERMS_DIR, self._dict_current.file, content)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存失败", f"词典保存失败：{exc}", parent=self)
            return False
        self._dict_counts[self._dict_current.file] = count
        self._dict_dirty = False
        self.dict_editor.edit_modified(False)
        self._update_dict_badges()
        self._update_dict_status()
        self._refresh_banner()
        if not silent:
            if count == 0:
                messagebox.showwarning("已保存，但生效词条为 0", "文件已保存，但没有任何生效词条。\n\n请确认真实名称单独占一行，行首没有 #；# 开头的行是注释，工具会忽略。", parent=self)
            else:
                total = sum(self._dict_counts.values())
                self.dict_status.configure(text=f"✓ 已保存：{self._dict_current.title} {count} 条，全部词典共 {total} 条，立即生效", fg=SUCCESS)
                self._append_log(f"已更新并生效「{self._dict_current.title}」词典：{count} 条；全部词典合计 {total} 条。", "ok")
        return True

    def _revert_dict(self) -> None:
        if not self._dict_current:
            return
        self._dict_loading = True
        self.dict_editor.delete("1.0", "end")
        self.dict_editor.insert("1.0", read_term_file(TERMS_DIR, self._dict_current.file))
        self.dict_editor.edit_reset()
        self.dict_editor.edit_modified(False)
        self._dict_loading = False
        self._dict_dirty = False
        self._update_dict_status()

    # ------------------------------------------------------------------ 还原页
    def _build_restore_page(self) -> None:
        page = self.pages["restore"]
        self._page_header(page, "文字稿还原", "仅文本、DOCX、PPTX、XLSX 的文字/公式可还原；PDF、图片、OCR 重建稿及已删除的图片印章不可还原。")
        card = self._card(page)
        card.pack(fill="both", expand=True, padx=28, pady=(0, 10))
        top = tk.Frame(card, bg=CARD)
        top.pack(fill="x", padx=18, pady=(14, 8))
        tk.Label(top, text="① 选择要还原的脱敏稿", font=(FONT, 12, "bold"), bg=CARD, fg=TEXT).pack(side="left")
        self.btn_restore_clear = self._button(top, "清空", self._clear_restore_files, "secondary", small=True)
        self.btn_restore_clear.pack(side="right", padx=(6, 0))
        self.btn_restore_remove = self._button(top, "移除选中", self._remove_selected_restore, "secondary", small=True)
        self.btn_restore_remove.pack(side="right", padx=(6, 0))
        self.btn_restore_add = self._button(top, "＋ 添加文件", self._add_restore_files, "secondary", small=True)
        self.btn_restore_add.pack(side="right", padx=(6, 0))
        self._restore_controls.extend([self.btn_restore_add, self.btn_restore_remove, self.btn_restore_clear])
        tree_wrap = tk.Frame(card, bg=CARD)
        tree_wrap.pack(fill="both", expand=True, padx=18)
        self.restore_tree = ttk.Treeview(tree_wrap, columns=("name", "type", "size", "state", "hits"), show="headings", height=4)
        for column, label, width, anchor, stretch in [("name", "文件名", 278, "w", True), ("type", "格式", 66, "center", False), ("size", "大小", 84, "e", False), ("state", "状态", 132, "center", False), ("hits", "还原结果", 300, "w", True)]:
            self.restore_tree.heading(column, text=label)
            self.restore_tree.column(column, width=width, minwidth=60, anchor=anchor, stretch=stretch)
        rs = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.restore_tree.yview)
        self.restore_tree.configure(yscrollcommand=rs.set)
        self.restore_tree.pack(side="left", fill="both", expand=True)
        rs.pack(side="right", fill="y")
        for tag, color in (("ok", SUCCESS), ("error", DANGER), ("busy", PRIMARY), ("warn", WARN), ("idle", "#475569")):
            self.restore_tree.tag_configure(tag, foreground=color)
        self.restore_empty_label = tk.Label(tree_wrap, text="尚未添加脱敏稿。可还原格式：.txt .md .csv .json 等文本、.docx、.pptx、.xlsx。", font=(FONT, 10), bg=CARD, fg="#94a3b8")
        self.restore_empty_label.place(relx=0.5, rely=0.56, anchor="center")
        self.restore_log = tk.Text(card, height=3, bg="#f8fafc", fg="#334155", relief="flat", bd=0, font=(FONT, 9), wrap="word", padx=12, pady=6, highlightbackground=BORDER, highlightthickness=1, state="disabled")
        self.restore_log.pack(fill="x", padx=18, pady=(8, 14))
        for tag, color in (("error", DANGER), ("ok", SUCCESS), ("warn", WARN), ("muted", MUTED)):
            self.restore_log.tag_configure(tag, foreground=color)

        settings = self._card(page)
        settings.pack(fill="x", padx=28, pady=(0, 10))
        tk.Label(settings, text="② 选择本地对照表与还原输出位置", font=(FONT, 12, "bold"), bg=CARD, fg=TEXT).pack(anchor="w", padx=18, pady=(12, 8))
        rows = tk.Frame(settings, bg=CARD)
        rows.pack(fill="x", padx=18, pady=(0, 10))
        rows.grid_columnconfigure(1, weight=1)
        tk.Label(rows, text="对照表文件", font=(FONT, 10), bg=CARD, fg=TEXT, width=12, anchor="w").grid(row=0, column=0, pady=4, sticky="w")
        self.restore_mapping_entry = tk.Entry(rows, textvariable=self.var_restore_mapping, font=(FONT, 10), bg="#f8fafc", fg=TEXT, relief="flat", highlightbackground=BORDER, highlightthickness=1, insertbackground=TEXT)
        self.restore_mapping_entry.grid(row=0, column=1, sticky="ew", ipady=6, padx=(6, 8))
        self.btn_restore_mapping_file = self._button(rows, "选择 mapping.json…", self._choose_restore_mapping_file, "secondary", small=True)
        self.btn_restore_mapping_file.grid(row=0, column=2, padx=(0, 6))
        self.btn_restore_mapping_dir = self._button(rows, "选择目录…", self._choose_restore_mapping_dir, "secondary", small=True)
        self.btn_restore_mapping_dir.grid(row=0, column=3)
        tk.Label(rows, text="还原输出到", font=(FONT, 10), bg=CARD, fg=TEXT, width=12, anchor="w").grid(row=1, column=0, pady=4, sticky="w")
        self.restore_output_entry = tk.Entry(rows, textvariable=self.var_restore_output, font=(FONT, 10), bg="#f8fafc", fg=TEXT, readonlybackground="#f8fafc", relief="flat", highlightbackground=BORDER, highlightthickness=1)
        self.restore_output_entry.configure(state="readonly")
        self.restore_output_entry.grid(row=1, column=1, sticky="ew", ipady=6, padx=(6, 8))
        self.btn_restore_output_dir = self._button(rows, "更改…", self._choose_restore_output_dir, "secondary", small=True)
        self.btn_restore_output_dir.grid(row=1, column=2, sticky="w")
        self._restore_controls.extend([self.btn_restore_mapping_file, self.btn_restore_mapping_dir, self.btn_restore_output_dir])
        opts = tk.Frame(settings, bg=CARD)
        opts.pack(fill="x", padx=18, pady=(0, 10))
        self.chk_restore_overwrite = ttk.Checkbutton(opts, text="允许覆盖还原输出目录中已有同名文件", variable=self.var_restore_overwrite, style="Card.TCheckbutton")
        self.chk_restore_overwrite.pack(side="left", padx=(0, 22))
        self.chk_restore_auto_open = ttk.Checkbutton(opts, text="成功后自动打开还原输出文件夹", variable=self.var_restore_auto_open, style="Card.TCheckbutton")
        self.chk_restore_auto_open.pack(side="left")

        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", padx=28, pady=(0, 16))
        left = tk.Frame(bar, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, textvariable=self.restore_status_title, font=(FONT, 11, "bold"), bg=BG, fg=TEXT).pack(anchor="w")
        tk.Label(left, textvariable=self.restore_status_detail, font=(FONT, 9), bg=BG, fg=MUTED).pack(anchor="w", pady=(2, 5))
        self.restore_progress = ttk.Progressbar(left, style="Work.Horizontal.TProgressbar", mode="determinate", maximum=1)
        self.restore_progress.pack(anchor="w", fill="x", padx=(0, 24))
        self.btn_restore = self._button(bar, "开始还原  →", self._start_restore, "primary")
        self.btn_restore.pack(side="right")
        self._restore_controls.append(self.btn_restore)

    def _toggle_restore_mapping_entry(self) -> None:
        self.restore_mapping_entry.configure(state="disabled" if self._busy else "normal")

    def _append_restore_log(self, text: str, tag: str = "") -> None:
        self.restore_log.configure(state="normal")
        self.restore_log.insert("end", text + "\n", (tag,) if tag else ())
        self.restore_log.see("end")
        self.restore_log.configure(state="disabled")

    def _add_restore_files(self) -> None:
        patterns = " ".join("*" + suffix for suffix in sorted(RESTORE_SUFFIXES))
        paths = filedialog.askopenfilenames(title="选择脱敏后的文字稿", filetypes=[("可还原的文字稿", patterns), ("所有文件", "*.*")])
        if not paths:
            return
        skipped: list[str] = []
        for raw in paths:
            path = Path(raw)
            if path.suffix.lower() not in RESTORE_SUFFIXES or path.name.startswith("~$"):
                skipped.append(path.name)
                continue
            try:
                resolved = path.resolve()
                size = path.stat().st_size
            except OSError:
                skipped.append(path.name)
                continue
            if any(entry.item.path == resolved for entry in self._restore_files.values()):
                continue
            self._restore_counter += 1
            iid = f"restore_{self._restore_counter}"
            self._restore_files[iid] = _QueuedFile(InputFile(resolved, Path(".")), size, iid)
            self.restore_tree.insert("", "end", iid=iid, values=(path.name, path.suffix.lower().lstrip(".").upper(), human_size(size), "待还原", "—"), tags=("idle",))
        if self._restore_files:
            self.restore_empty_label.place_forget()
        if skipped:
            messagebox.showinfo("部分文件未添加", "以下文件不可还原（PDF、图片、OCR 重建稿及旧版 .doc/.wps 不直接还原）：\n\n" + "\n".join(skipped[:12]), parent=self)

    def _remove_selected_restore(self) -> None:
        for iid in list(self.restore_tree.selection()):
            self._restore_files.pop(iid, None)
            self.restore_tree.delete(iid)
        if not self._restore_files:
            self.restore_empty_label.place(relx=0.5, rely=0.56, anchor="center")

    def _clear_restore_files(self) -> None:
        for iid in list(self._restore_files):
            self.restore_tree.delete(iid)
        self._restore_files.clear()
        self.restore_empty_label.place(relx=0.5, rely=0.56, anchor="center")
        self.restore_progress.configure(value=0, maximum=1)
        self.restore_status_title.set("就绪")
        self.restore_status_detail.set("文件列表已清空。")

    def _choose_restore_mapping_file(self) -> None:
        initial = Path(self.var_restore_mapping.get()).expanduser().parent if self.var_restore_mapping.get().strip() else Path.home() / "Documents" / "脱敏工作台"
        if str(initial) and not initial.exists():
            initial = Path.home()
        chosen = filedialog.askopenfilename(title="选择 mapping.json", initialdir=str(initial), filetypes=[("映射表", "*.json"), ("所有文件", "*.*")])
        if chosen:
            self.var_restore_mapping.set(chosen)

    def _choose_restore_mapping_dir(self) -> None:
        initial = Path(self.var_restore_mapping.get()).expanduser().parent if self.var_restore_mapping.get().strip() else Path.home() / "Documents" / "脱敏工作台"
        if str(initial) and not initial.exists():
            initial = Path.home()
        chosen = filedialog.askdirectory(title="选择包含 mapping.json 的对照表目录", initialdir=str(initial), mustexist=True)
        if chosen:
            self.var_restore_mapping.set(str(Path(chosen) / "mapping.json"))

    def _choose_restore_output_dir(self) -> None:
        initial = Path(self.var_restore_output.get()).expanduser().parent
        initial.mkdir(parents=True, exist_ok=True)
        chosen = filedialog.askdirectory(title="选择还原输出文件夹", initialdir=str(initial), mustexist=False)
        if chosen:
            self.var_restore_output.set(chosen)

    def _start_restore(self) -> None:
        if self._busy:
            return
        if not self._restore_files:
            messagebox.showwarning("还没有脱敏稿", "请先添加要还原的脱敏稿文件。", parent=self)
            return
        raw_mapping = self.var_restore_mapping.get().strip()
        if not raw_mapping:
            messagebox.showwarning("未选择对照表", "请选择本次脱敏时保存的 mapping.json 或包含它的目录。", parent=self)
            return
        try:
            mapping_file = resolve_mapping_path(raw_mapping)
        except OSError as exc:
            messagebox.showerror("映射表路径错误", str(exc), parent=self)
            return
        if not mapping_file.is_file():
            messagebox.showwarning("找不到对照表", f"找不到文件：\n{mapping_file}\n\n请确认选择的是脱敏时保存的 mapping.json。", parent=self)
            return
        output_root = Path(self.var_restore_output.get().strip()).expanduser()
        if not str(output_root).strip():
            messagebox.showwarning("还原输出目录为空", "请选择还原输出文件夹。", parent=self)
            return
        items = self._worker_items(self._restore_files)
        total = len(items)
        overwrite = bool(self.var_restore_overwrite.get())
        self._set_busy(True)
        self.restore_progress.configure(maximum=max(total, 1), value=0)
        self.restore_status_title.set("正在还原…")
        self.restore_status_detail.set(f"正在读取本地对照表，共 {total} 个文件。还原只恢复文字占位符/公式，不恢复已删除的图片或元数据。")
        self._append_restore_log(f"开始还原 {total} 个文件，对照表：{mapping_file.name}", "muted")
        for iid in self._restore_files:
            self.restore_tree.set(iid, "state", "等待还原")
            self.restore_tree.set(iid, "hits", "—")
            self.restore_tree.item(iid, tags=("idle",))

        def on_start(index: int, count: int, item: InputFile) -> None:
            self._events.put(("restore_start", (index, count, item.path)))

        def on_done(index: int, count: int, item: InputFile, result: GuiResult) -> None:
            self._events.put(("restore_done", (index, count, item.path, result)))

        def run() -> None:
            try:
                results = restore_files(items, STRICT_CONFIG, mapping_file, output_root, overwrite, on_start, on_done)
                self._events.put(("restore_finished", results))
            except Exception as exc:  # noqa: BLE001
                self._events.put(("fatal", ("restore", f"{type(exc).__name__}: {exc}")))

        threading.Thread(target=run, daemon=True, name="redactor-restore").start()

    def _log_restore_result(self, result: GuiResult) -> None:
        name = result.source.name
        if result.status == "ok":
            self._append_restore_log(f"[已还原] {name} → {result.output.name if result.output else ''}：{_format_counts(result.counts)}", "ok")
            for warning in result.warnings:
                self._append_restore_log(f"    注意：{warning}", "warn")
        elif result.status == "skipped_exists":
            self._append_restore_log(f"[跳过] {name}：输出文件已存在", "warn")
        else:
            self._append_restore_log(f"[失败] {name}：{result.error}", "error")

    def _finish_restore(self, results: list[GuiResult]) -> None:
        self._set_busy(False)
        ok = [r for r in results if r.status == "ok"]
        skipped = [r for r in results if r.status == "skipped_exists"]
        failed = [r for r in results if r.status == "error"]
        totals: Counter[str] = Counter()
        for result in ok:
            totals.update(result.counts)
        output_root = Path(self.var_restore_output.get().strip()).expanduser()
        self.restore_status_title.set("还原完成" if ok else "还原未完成")
        self.restore_status_detail.set(f"成功 {len(ok)} 个，跳过 {len(skipped)} 个，失败 {len(failed)} 个；共恢复 {sum(totals.values())} 处占位符。")
        self._append_restore_log(f"还原结束：成功 {len(ok)} 个、跳过 {len(skipped)} 个、失败 {len(failed)} 个，共恢复 {sum(totals.values())} 处。", "muted")
        if ok and bool(self.var_restore_auto_open.get()):
            try:
                output_root.mkdir(parents=True, exist_ok=True)
                os.startfile(str(output_root))  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        lines = [f"成功：{len(ok)} 个", f"跳过：{len(skipped)} 个", f"失败：{len(failed)} 个", f"共恢复：{sum(totals.values())} 处", "", f"还原输出目录：\n{output_root}", "", "还原稿含原始敏感信息，请按原件同等要求保管。" ]
        if failed:
            messagebox.showwarning("还原完成（有文件失败）", "\n".join(lines) + "\n\n失败详情见还原记录。", parent=self)
        elif ok:
            messagebox.showinfo("还原完成", "\n".join(lines), parent=self)
        else:
            messagebox.showwarning("没有生成还原文件", "\n".join(lines), parent=self)
        if ok:
            self.var_restore_output.set(str(Path.home() / "Documents" / "脱敏工作台" / f"还原结果_{_now_stamp()}"))
            self.restore_progress.configure(value=0, maximum=1)

    # ------------------------------------------------------------------ 使用说明页
    def _build_help_page(self) -> None:
        page = self.pages["help"]
        self._page_header(page, "使用说明", "按下面五步操作即可；软件已固定使用严格政府内文规则，无需命令行。")
        card = self._card(page)
        card.pack(fill="both", expand=True, padx=28, pady=(0, 18))
        text = tk.Text(card, bg=CARD, fg="#334155", relief="flat", bd=0, font=(FONT, 10), wrap="char", padx=22, pady=18, spacing1=3, spacing3=5, cursor="arrow", highlightthickness=0)
        scroll = ttk.Scrollbar(card, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=4)
        scroll.pack(side="right", fill="y", padx=(0, 4), pady=4)
        text.tag_configure("h", font=(FONT, 12, "bold"), foreground=TEXT, spacing1=10, spacing3=4)
        text.tag_configure("warn", foreground="#9a3412", background=WARN_BG, font=(FONT, 10, "bold"))
        text.tag_configure("ok", foreground="#166534", font=(FONT, 10, "bold"))
        text.tag_configure("small", foreground=MUTED, font=(FONT, 9))
        content = [
            ("warn", "最重要：先填写「单位词典」，否则单位名称不会自动消失\n"),
            ("", "工具不会猜你们单位叫什么。请点击左侧「单位词典」，至少在「单位名称」末尾追加你们的真实全称和简称，每行一个、行首不要加 #。再补内设机构、人员姓名、项目名称、地址、特定职务、内部代称。保存后立即生效；主界面顶部横幅显示已生效词条总数。\n"),
            ("h", "操作五步\n"),
            ("", "① 添加文件：在「文档脱敏」点击「添加文件」或「添加文件夹」。支持 .docx、.doc/.wps、有文字层或扫描版 PDF、.xlsx/.xlsm、.pptx、常见文本、图片。\n"),
            ("", "② 扫描预览：只读统计命中数量，不修改文件、不在界面显示原文。确认出现「单位名称」「姓名」等应有类别；若为 0，先补词典。\n"),
            ("", "③ 设置输出：默认结果保存在「文档 → 脱敏工作台」。若勾选保存对照表，务必把对照表放在与脱敏稿分开的安全目录。\n"),
            ("", "④ 开始脱敏：等待进度完成。成功后自动打开输出文件夹，可在列表中查看每个文件的替换数量和下方处理记录。脱敏永远不修改原文件。\n"),
            ("", "⑤ 人工复核：打开脱敏稿，搜索单位全称/简称/错写，检查字体、段落、表格、页眉页脚与扫描重排效果。确认无误后才能外发。\n"),
            ("h", "各格式会怎样\n"),
            ("", "• Word 内文：最适合本软件。保留字体、段落、表格等样式；全部图片、红头图、印章图、嵌入对象等不写入输出。文本变成长度略不同的【类别_编号】占位符，可能轻微重新折行。\n"),
            ("", "• 旧版 .doc/.wps：调用本机 WPS 自动转换后处理，输出 .docx。请使用普通权限运行；WPS 转换可能影响极复杂旧版式。\n"),
            ("", "• PDF：数字文字页保留文字排版并物理清理敏感内容和位图；扫描页按 OCR 结果重排为白底黑字，原字体、红章、签名、照片不保留，版式只能近似。\n"),
            ("", "• 照片/截图：OCR 后重绘，原像素全部丢弃。适合取文字，不适合保留原貌；识别错误或漏行需人工检查。\n"),
            ("", "• Excel：数值全部代号化，公式也变成可还原的【公式_编号】而不再计算；图片、图表、宏、超链接目标清除。\n"),
            ("", "• PPT：保留文字框、表格排版，删除图片、图表、嵌入对象、装饰形状等。\n"),
            ("h", "哪些可以还原\n"),
            ("", "文本、DOCX、PPTX、XLSX 的文字占位符和 Excel 公式可用「文字稿还原」+ 本地 mapping.json 恢复。PDF、照片、扫描重建稿、旧版 .doc/.wps 输出本身不可逆；已删除的图片、印章、宏、文档元数据也不会因还原而恢复。\n"),
            ("h", "安全与局限\n"),
            ("", "• 对照表 mapping.json 含原始敏感信息，敏感程度不低于原件，请单独保管，绝不可随脱敏稿外发。\n• 未列入词典的其他单位、专有名词、别称、独特措辞可能仍保留；日期、金额、数字、文号等会被代号化，但自动工具不能证明一份文字绝对无法被语义反推，必须人工保密审查。\n• 扫描件/图片依赖 OCR，可能错字或漏行；自动通过不等于审批通过。\n• 处理前备份原件，先用不涉密副本试跑。\n"),
            ("small", f"软件版本 v{__version__} · 严格规则配置：rules/strict-gov.yaml · 全部处理在本机完成，不联网、不上传。\n"),
        ]
        for tag, chunk in content:
            text.insert("end", chunk, (tag,) if tag else ())
        text.configure(state="disabled")

    # ------------------------------------------------------------------ 关闭
    def _on_close(self) -> None:
        if self._busy:
            if not messagebox.askyesno("任务正在进行", "当前仍有文档在处理，退出可能中断本次任务。确定要退出吗？", icon="warning", default=messagebox.NO, parent=self):
                return
        if getattr(self, "_dict_dirty", False) and self._current_page == "dict":
            self._save_dict(silent=True)
        self.destroy()


def main() -> None:
    selftest_output = os.environ.get("REDACTOR_SELFTEST_OUTPUT", "").strip()
    if selftest_output:
        from .selftest import run_selftest

        raise SystemExit(0 if run_selftest(selftest_output) else 1)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    app = RedactorApp(os.environ.get("REDACTOR_GUI_PAGE", "redact"))
    app.mainloop()


if __name__ == "__main__":
    main()
