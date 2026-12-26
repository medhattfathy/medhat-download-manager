"""Main desktop GUI window for Medhat Download Manager."""

from __future__ import annotations

import os
import re
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from typing import Dict, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw

try:
    import pystray
except Exception:
    pystray = None  # type: ignore

from core.engine import DownloadManager
from core.local_api import LocalAPIServer
from core.media_engine import is_streaming_url
from core.models import DownloadStatus, DownloadTask
from core.startup import is_autostart_enabled, set_autostart
from core.utils import (
    format_bytes,
    format_eta,
    format_speed,
    is_valid_url,
    open_file,
    reveal_in_folder,
)

from .dialogs import AddDownloadDialog, SettingsDialog, TaskDetailsDialog

APP_NAME = "Medhat Download Manager"
ACCENT = "#0ea5e9"
ACCENT_HOVER = "#0284c7"
SUCCESS = "#10b981"
WARNING = "#f59e0b"
DANGER = "#ef4444"
SIDEBAR_BG = ("#e2e8f0", "#0b1120")
CARD_BG = ("#ffffff", "#111c33")
TOOLBAR_BG = ("#f8fafc", "#0f172a")
MUTED = ("#475569", "#94a3b8")

DOWNLOADABLE_EXT_RE = re.compile(
    r"\.(zip|rar|7z|tar|gz|bz2|xz|iso|exe|msi|apk|dmg|mp4|mkv|avi|mov|webm|mp3|flac|wav|m4a|pdf|docx?|xlsx?|pptx?|epub|png|jpe?g|webp|bin)(?:$|\?)",
    re.IGNORECASE,
)

STATUS_COLORS: dict[DownloadStatus, str] = {
    DownloadStatus.DOWNLOADING: ACCENT,
    DownloadStatus.PROBING: "#38bdf8",
    DownloadStatus.MERGING: "#8b5cf6",
    DownloadStatus.QUEUED: "#64748b",
    DownloadStatus.PAUSED: WARNING,
    DownloadStatus.COMPLETED: SUCCESS,
    DownloadStatus.ERROR: DANGER,
}

CATEGORY_BADGES: dict[str, tuple[str, str]] = {
    "Video": ("VID", "#e11d48"),
    "Music": ("AUD", "#9333ea"),
    "Compressed": ("ZIP", "#d97706"),
    "Programs": ("APP", "#0284c7"),
    "Documents": ("DOC", "#059669"),
    "Images": ("IMG", "#0891b2"),
    "Other": ("FILE", "#475569"),
}

SPEED_PRESETS: dict[str, float] = {
    "Unlimited": 0,
    "256 KB/s": 256,
    "512 KB/s": 512,
    "1 MB/s": 1024,
    "2 MB/s": 2048,
    "5 MB/s": 5120,
    "10 MB/s": 10240,
}

SIDEBAR_FILTERS = [
    ("All", "All Downloads"),
    ("Active", "Downloading"),
    ("Completed", "Completed"),
    ("Paused", "Paused / Queued"),
    ("Video", "Video"),
    ("Music", "Music"),
    ("Compressed", "Compressed"),
    ("Programs", "Programs"),
    ("Documents", "Documents"),
    ("Images", "Images"),
    ("Other", "Other"),
]


class _TaskCardWidgets:
    """Cached widget references for flicker-free in-place updates."""

    def __init__(
        self,
        frame: ctk.CTkFrame,
        badge_lbl: ctk.CTkLabel,
        title_lbl: ctk.CTkLabel,
        status_pill: ctk.CTkLabel,
        progress_bar: ctk.CTkProgressBar,
        meta_lbl: ctk.CTkLabel,
        primary_btn: ctk.CTkButton,
        secondary_btn: ctk.CTkButton,
        details_btn: ctk.CTkButton,
        delete_btn: ctk.CTkButton,
        last_state: str,
    ) -> None:
        self.frame = frame
        self.badge_lbl = badge_lbl
        self.title_lbl = title_lbl
        self.status_pill = status_pill
        self.progress_bar = progress_bar
        self.meta_lbl = meta_lbl
        self.primary_btn = primary_btn
        self.secondary_btn = secondary_btn
        self.details_btn = details_btn
        self.delete_btn = delete_btn
        self.last_state = last_state


class MedhatDMApp(ctk.CTk):
    def __init__(self, start_minimized: bool = False) -> None:
        super().__init__()
        self.manager = DownloadManager()
        saved_theme = str(self.manager.storage.get_setting("theme", "dark"))
        ctk.set_appearance_mode(saved_theme)
        ctk.set_default_color_theme("blue")

        self.title(APP_NAME)
        self.geometry("1120x700")
        self.minsize(920, 560)

        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            self._assets_dir = Path(meipass) / "assets"
        else:
            self._assets_dir = Path(__file__).resolve().parent.parent / "assets"
        self._load_icons()

        self._active_filter = "All"
        self._search_query = ""
        self._cards: Dict[str, _TaskCardWidgets] = {}
        self._filter_buttons: Dict[str, ctk.CTkButton] = {}
        self._last_clipboard = ""
        self._detected_url: Optional[str] = None
        self._dirty_structure = True
        self._empty_label: Optional[ctk.CTkLabel] = None
        self._tray_icon = None
        self._tray_notice_shown = False
        self._is_quitting = False

        # Start local browser bridge API if enabled
        self.api_server: Optional[LocalAPIServer] = None
        self._sync_api_server()

        self.manager.add_listener(self._on_task_update_bg)
        self.manager.add_completion_listener(self._on_task_completed_bg)

        self._build_layout()
        self._setup_tray()
        self.protocol("WM_DELETE_WINDOW", self._on_close_button)

        # Prime clipboard so existing clipboard content doesn't trigger immediately
        try:
            self._last_clipboard = self.clipboard_get().strip()
        except Exception:
            self._last_clipboard = ""

        self._rebuild_list()
        self._ui_tick()
        self._clipboard_tick()

        if start_minimized and self._tray_icon is not None:
            self.after(50, self.withdraw)

    def _load_icons(self) -> None:
        ico_path = self._assets_dir / "medhat_dm.ico"
        png_path = self._assets_dir / "logo.png"
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass
        self._logo_img = None
        if png_path.exists():
            try:
                pil_img = Image.open(png_path)
                self._logo_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(34, 34))
            except Exception:
                pass

    def _sync_api_server(self) -> None:
        enabled = bool(self.manager.storage.get_setting("browser_api_enabled", True))
        port = int(self.manager.storage.get_setting("browser_api_port", 17890))
        if enabled and self.api_server is None:
            srv = LocalAPIServer(
                self.manager,
                port=port,
                on_added=self._on_api_added_bg,
                on_show=lambda: self.after(0, self._show_from_tray),
            )
            if srv.start():
                self.api_server = srv
        elif not enabled and self.api_server is not None:
            self.api_server.stop()
            self.api_server = None

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ── Sidebar ──
        sidebar = ctk.CTkFrame(self, width=230, corner_radius=0, fg_color=SIDEBAR_BG)
        sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        sidebar.grid_propagate(False)

        brand = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=16, pady=(18, 12))
        if self._logo_img:
            ctk.CTkLabel(brand, image=self._logo_img, text="").pack(side="left", padx=(0, 10))
        title_box = ctk.CTkFrame(brand, fg_color="transparent")
        title_box.pack(side="left", fill="x")
        ctk.CTkLabel(
            title_box, text="Medhat DM", font=ctk.CTkFont(size=18, weight="bold"), anchor="w"
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_box, text="Free • Fast • Resumable", font=ctk.CTkFont(size=11), text_color=MUTED
        ).pack(anchor="w")

        ctk.CTkButton(
            sidebar,
            text="+  Add New Download",
            height=40,
            corner_radius=10,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=lambda: self._open_add_dialog(),
        ).pack(fill="x", padx=16, pady=(4, 14))

        # Category filter buttons
        nav_scroll = ctk.CTkScrollableFrame(sidebar, fg_color="transparent")
        nav_scroll.pack(fill="both", expand=True, padx=8)
        for key, label in SIDEBAR_FILTERS:
            btn = ctk.CTkButton(
                nav_scroll,
                text=f"  {label}",
                anchor="w",
                height=34,
                corner_radius=8,
                fg_color=ACCENT if key == self._active_filter else "transparent",
                text_color="#ffffff" if key == self._active_filter else ("#0f172a", "#e2e8f0"),
                hover_color=("gray80", "#1e293b"),
                font=ctk.CTkFont(size=13, weight="bold" if key == self._active_filter else "normal"),
                command=lambda k=key: self._set_filter(k),
            )
            btn.pack(fill="x", pady=2)
            self._filter_buttons[key] = btn

        # Sidebar footer
        footer = ctk.CTkFrame(sidebar, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=12)
        ctk.CTkButton(
            footer,
            text="Settings",
            height=34,
            fg_color=("gray80", "#1e293b"),
            hover_color=("gray70", "#334155"),
            text_color=("#0f172a", "#f8fafc"),
            command=self._open_settings,
        ).pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.theme_btn = ctk.CTkButton(
            footer,
            text="Theme",
            width=66,
            height=34,
            fg_color=("gray80", "#1e293b"),
            hover_color=("gray70", "#334155"),
            text_color=("#0f172a", "#f8fafc"),
            command=self._toggle_theme,
        )
        self.theme_btn.pack(side="right")

        # ── Main Area ──
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_rowconfigure(1, weight=1)
        main.grid_columnconfigure(0, weight=1)

        # Toolbar
        toolbar = ctk.CTkFrame(main, height=60, corner_radius=0, fg_color=TOOLBAR_BG)
        toolbar.grid(row=0, column=0, sticky="ew")

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._on_search_change())
        search_entry = ctk.CTkEntry(
            toolbar,
            textvariable=self.search_var,
            placeholder_text="Search downloads by name or URL…",
            width=260,
            height=34,
            corner_radius=8,
        )
        search_entry.pack(side="left", padx=(16, 10), pady=13)

        ctk.CTkButton(
            toolbar,
            text="Resume All",
            width=96,
            height=34,
            fg_color=SUCCESS,
            hover_color="#059669",
            command=self.manager.resume_all,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            toolbar,
            text="Pause All",
            width=86,
            height=34,
            fg_color=WARNING,
            hover_color="#d97706",
            text_color="#0f172a",
            command=self.manager.pause_all,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            toolbar,
            text="Downloads Folder",
            width=124,
            height=34,
            fg_color=("gray80", "#1e293b"),
            hover_color=("gray70", "#334155"),
            text_color=("#0f172a", "#f8fafc"),
            command=self._open_default_folder,
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            toolbar,
            text="Clear Completed",
            width=120,
            height=34,
            fg_color="transparent",
            border_width=1,
            border_color=("#94a3b8", "#475569"),
            hover_color=("#e2e8f0", "#1e293b"),
            text_color=("#0f172a", "#e2e8f0"),
            command=self._clear_completed,
        ).pack(side="left", padx=4)

        # Speed limit preset menu (right)
        saved_kbps = float(self.manager.storage.get_setting("speed_limit_kbps", 0) or 0)
        initial_preset = next(
            (k for k, v in SPEED_PRESETS.items() if abs(v - saved_kbps) < 0.5),
            f"{int(saved_kbps)} KB/s" if saved_kbps > 0 else "Unlimited",
        )
        self.speed_var = tk.StringVar(value=initial_preset)
        speed_menu = ctk.CTkOptionMenu(
            toolbar,
            values=list(SPEED_PRESETS.keys()),
            variable=self.speed_var,
            width=118,
            height=34,
            fg_color=("gray80", "#1e293b"),
            button_color=ACCENT,
            text_color=("#0f172a", "#f8fafc"),
            command=self._on_speed_preset,
        )
        speed_menu.pack(side="right", padx=(6, 16))
        ctk.CTkLabel(toolbar, text="Limit:", text_color=MUTED, font=ctk.CTkFont(size=12)).pack(
            side="right"
        )

        # Downloads scroll container
        self.list_frame = ctk.CTkScrollableFrame(main, fg_color="transparent")
        self.list_frame.grid(row=1, column=0, sticky="nsew", padx=14, pady=(10, 4))
        self.list_frame.grid_columnconfigure(0, weight=1)

        # Clipboard toast bar (hidden until URL detected)
        self.toast_bar = ctk.CTkFrame(main, fg_color="#0c4a6e", corner_radius=8)
        self.toast_lbl = ctk.CTkLabel(
            self.toast_bar, text="", text_color="#e0f2fe", font=ctk.CTkFont(size=12)
        )
        self.toast_lbl.pack(side="left", padx=12, pady=8, fill="x", expand=True)
        ctk.CTkButton(
            self.toast_bar,
            text="Dismiss",
            width=72,
            height=28,
            fg_color="transparent",
            border_width=1,
            border_color="#7dd3fc",
            text_color="#e0f2fe",
            command=self._dismiss_toast,
        ).pack(side="right", padx=(4, 10), pady=6)
        ctk.CTkButton(
            self.toast_bar,
            text="Download",
            width=90,
            height=28,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            command=self._download_detected_url,
        ).pack(side="right", padx=4, pady=6)

        # ── Status Bar ──
        statusbar = ctk.CTkFrame(self, height=30, corner_radius=0, fg_color=TOOLBAR_BG)
        statusbar.grid(row=1, column=1, sticky="ew")
        self.status_left = ctk.CTkLabel(
            statusbar, text="Ready", font=ctk.CTkFont(size=12), text_color=MUTED
        )
        self.status_left.pack(side="left", padx=16, pady=4)
        self.status_right = ctk.CTkLabel(
            statusbar, text="↓ 0 B/s", font=ctk.CTkFont(size=12, weight="bold"), text_color=ACCENT
        )
        self.status_right.pack(side="right", padx=16, pady=4)

    def _toggle_theme(self) -> None:
        current = ctk.get_appearance_mode().lower()
        nxt = "light" if current == "dark" else "dark"
        ctk.set_appearance_mode(nxt)
        self.manager.storage.set_setting("theme", nxt)

    def _set_filter(self, key: str) -> None:
        self._active_filter = key
        for k, btn in self._filter_buttons.items():
            active = k == key
            btn.configure(
                fg_color=ACCENT if active else "transparent",
                text_color="#ffffff" if active else ("#0f172a", "#e2e8f0"),
                font=ctk.CTkFont(size=13, weight="bold" if active else "normal"),
            )
        self._dirty_structure = True
        self._rebuild_list()

    def _on_search_change(self) -> None:
        self._search_query = self.search_var.get().strip().lower()
        self._dirty_structure = True
        self._rebuild_list()

    def _on_speed_preset(self, label: str) -> None:
        kbps = SPEED_PRESETS.get(label, 0.0)
        self.manager.set_global_speed_limit_kbps(kbps)

    def _open_default_folder(self) -> None:
        d = Path(str(self.manager.storage.get_setting("default_save_dir")))
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))

    def _clear_completed(self) -> None:
        completed = [t for t in self.manager.list_tasks() if t.status == DownloadStatus.COMPLETED]
        if not completed:
            messagebox.showinfo("Clear Completed", "No completed downloads to clear.", parent=self)
            return
        if messagebox.askyesno(
            "Clear Completed",
            f"Clear {len(completed)} completed download(s) from the list?\n(Your downloaded files on disk will NOT be deleted.)",
            parent=self,
        ):
            self.manager.clear_completed()
            self._dirty_structure = True
            self._rebuild_list()

    def _open_add_dialog(self, initial_url: str = "") -> None:
        if not initial_url:
            try:
                clip = self.clipboard_get().strip()
                if is_valid_url(clip):
                    initial_url = clip
            except Exception:
                pass
        AddDownloadDialog(self, self.manager, initial_url=initial_url, on_added=lambda _t: self._mark_dirty())

    def _open_details(self, task_id: str) -> None:
        TaskDetailsDialog(self, self.manager, task_id)

    def _open_settings(self) -> None:
        def after_save() -> None:
            saved_kbps = float(self.manager.storage.get_setting("speed_limit_kbps", 0) or 0)
            label = next(
                (k for k, v in SPEED_PRESETS.items() if abs(v - saved_kbps) < 0.5),
                f"{int(saved_kbps)} KB/s" if saved_kbps > 0 else "Unlimited",
            )
            self.speed_var.set(label)
            self._sync_api_server()

        SettingsDialog(self, self.manager, on_saved=after_save)

    def _mark_dirty(self) -> None:
        self._dirty_structure = True

    def _on_task_update_bg(self, _task: DownloadTask) -> None:
        # Lightweight flag; actual widget mutation runs on main Tk thread inside _ui_tick
        return

    def _on_task_completed_bg(self, task: DownloadTask) -> None:
        if bool(self.manager.storage.get_setting("auto_open_folder", False)):
            self.after(0, lambda: reveal_in_folder(task.output_path))
        self._dirty_structure = True

    def _matches_filter(self, task: DownloadTask) -> bool:
        f = self._active_filter
        if f == "Active" and task.status not in {
            DownloadStatus.DOWNLOADING,
            DownloadStatus.PROBING,
            DownloadStatus.MERGING,
        }:
            return False
        elif f == "Completed" and task.status != DownloadStatus.COMPLETED:
            return False
        elif f == "Paused" and task.status not in {
            DownloadStatus.PAUSED,
            DownloadStatus.QUEUED,
            DownloadStatus.ERROR,
        }:
            return False
        elif f not in {"All", "Active", "Completed", "Paused"} and task.category != f:
            return False

        if self._search_query:
            haystack = f"{task.filename} {task.url}".lower()
            if self._search_query not in haystack:
                return False
        return True

    def _create_task_card(self, task: DownloadTask) -> _TaskCardWidgets:
        card = ctk.CTkFrame(self.list_frame, fg_color=CARD_BG, corner_radius=12, border_width=1, border_color=("#cbd5e1", "#1e293b"))
        card.pack(fill="x", pady=5, padx=2)
        card.grid_columnconfigure(1, weight=1)

        badge_text, badge_color = CATEGORY_BADGES.get(task.category, ("FILE", "#475569"))
        badge_lbl = ctk.CTkLabel(
            card,
            text=badge_text,
            width=48,
            height=48,
            corner_radius=10,
            fg_color=badge_color,
            text_color="#ffffff",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        badge_lbl.grid(row=0, column=0, rowspan=3, padx=(12, 12), pady=12)

        top_row = ctk.CTkFrame(card, fg_color="transparent")
        top_row.grid(row=0, column=1, sticky="ew", pady=(10, 2))
        top_row.grid_columnconfigure(0, weight=1)

        title_lbl = ctk.CTkLabel(
            top_row,
            text=task.filename or task.url,
            anchor="w",
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        title_lbl.grid(row=0, column=0, sticky="ew")

        status_pill = ctk.CTkLabel(
            top_row,
            text=task.status.value.upper(),
            width=96,
            height=22,
            corner_radius=11,
            fg_color=STATUS_COLORS.get(task.status, "#64748b"),
            text_color="#ffffff",
            font=ctk.CTkFont(size=10, weight="bold"),
        )
        status_pill.grid(row=0, column=1, padx=(8, 4))

        progress_bar = ctk.CTkProgressBar(
            card,
            height=8,
            corner_radius=4,
            progress_color=STATUS_COLORS.get(task.status, ACCENT),
        )
        progress_bar.grid(row=1, column=1, sticky="ew", pady=4, padx=(0, 8))
        progress_bar.set(task.progress / 100.0)

        meta_lbl = ctk.CTkLabel(
            card,
            text="",
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=MUTED,
        )
        meta_lbl.grid(row=2, column=1, sticky="ew", pady=(2, 10))

        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.grid(row=0, column=2, rowspan=3, padx=(6, 12), pady=10)

        primary_btn = ctk.CTkButton(actions, text="Pause", width=74, height=30)
        primary_btn.grid(row=0, column=0, padx=3, pady=2)

        secondary_btn = ctk.CTkButton(
            actions,
            text="Folder",
            width=66,
            height=30,
            fg_color=("gray80", "#1e293b"),
            hover_color=("gray70", "#334155"),
            text_color=("#0f172a", "#f8fafc"),
        )
        secondary_btn.grid(row=0, column=1, padx=3, pady=2)

        details_btn = ctk.CTkButton(
            actions,
            text="Details",
            width=66,
            height=30,
            fg_color=("gray80", "#1e293b"),
            hover_color=("gray70", "#334155"),
            text_color=("#0f172a", "#f8fafc"),
            command=lambda tid=task.id: self._open_details(tid),
        )
        details_btn.grid(row=1, column=0, padx=3, pady=2)

        delete_btn = ctk.CTkButton(
            actions,
            text="Remove",
            width=66,
            height=30,
            fg_color="transparent",
            border_width=1,
            border_color=DANGER,
            text_color=DANGER,
            hover_color=("#fee2e2", "#450a0a"),
            command=lambda tid=task.id: self._confirm_remove(tid),
        )
        delete_btn.grid(row=1, column=1, padx=3, pady=2)

        widgets = _TaskCardWidgets(
            frame=card,
            badge_lbl=badge_lbl,
            title_lbl=title_lbl,
            status_pill=status_pill,
            progress_bar=progress_bar,
            meta_lbl=meta_lbl,
            primary_btn=primary_btn,
            secondary_btn=secondary_btn,
            details_btn=details_btn,
            delete_btn=delete_btn,
            last_state="",
        )
        self._update_task_card(widgets, task)
        return widgets

    def _update_task_card(self, w: _TaskCardWidgets, task: DownloadTask) -> None:
        badge_text, badge_color = CATEGORY_BADGES.get(task.category, ("FILE", "#475569"))
        w.badge_lbl.configure(text=badge_text, fg_color=badge_color)

        display_name = task.filename or task.url
        if len(display_name) > 64:
            display_name = display_name[:61] + "…"
        w.title_lbl.configure(text=display_name)

        color = STATUS_COLORS.get(task.status, ACCENT)
        w.status_pill.configure(text=task.status.value.upper(), fg_color=color)
        w.progress_bar.configure(progress_color=color)
        w.progress_bar.set(task.progress / 100.0)

        parts = [f"{format_bytes(task.downloaded)} / {format_bytes(task.total_size)}"]
        if task.total_size > 0:
            parts.append(f"{task.progress:.1f}%")
        if task.status == DownloadStatus.DOWNLOADING:
            parts.append(format_speed(task.speed_bps))
            parts.append(f"ETA {format_eta(task.eta_seconds)}")
            parts.append(f"yt-dlp ({task.media_format})" if task.is_media else f"{len(task.segments)} segs")
        elif task.status == DownloadStatus.COMPLETED:
            parts.append("Verified SHA-256" if task.sha256 else "Done")
        elif task.status == DownloadStatus.ERROR and task.error_msg:
            err = task.error_msg if len(task.error_msg) <= 46 else task.error_msg[:43] + "…"
            parts.append(err)
        elif task.supports_range and task.status == DownloadStatus.PAUSED:
            parts.append("Resumable")
        w.meta_lbl.configure(text="  •  ".join(parts))

        if w.last_state != task.status.value:
            w.last_state = task.status.value
            tid = task.id
            if task.status in {DownloadStatus.DOWNLOADING, DownloadStatus.PROBING, DownloadStatus.QUEUED}:
                w.primary_btn.configure(
                    text="Pause",
                    fg_color=WARNING,
                    hover_color="#d97706",
                    text_color="#0f172a",
                    command=lambda t=tid: self.manager.pause_task(t),
                )
                w.secondary_btn.configure(
                    text="Folder",
                    command=lambda t=tid: self._reveal_task(t),
                )
            elif task.status in {DownloadStatus.PAUSED, DownloadStatus.ERROR}:
                w.primary_btn.configure(
                    text="Resume" if task.status == DownloadStatus.PAUSED else "Retry",
                    fg_color=ACCENT,
                    hover_color=ACCENT_HOVER,
                    text_color="#ffffff",
                    command=lambda t=tid: self.manager.resume_task(t),
                )
                w.secondary_btn.configure(
                    text="Restart",
                    command=lambda t=tid: self.manager.restart_task(t),
                )
            elif task.status == DownloadStatus.COMPLETED:
                w.primary_btn.configure(
                    text="Open",
                    fg_color=SUCCESS,
                    hover_color="#059669",
                    text_color="#ffffff",
                    command=lambda t=tid: self._open_task(t),
                )
                w.secondary_btn.configure(
                    text="Folder",
                    command=lambda t=tid: self._reveal_task(t),
                )
            else:
                w.primary_btn.configure(
                    text="Merging…",
                    fg_color="#8b5cf6",
                    text_color="#ffffff",
                    command=lambda: None,
                )

    def _open_task(self, task_id: str) -> None:
        t = self.manager.get_task(task_id)
        if t and t.output_path.exists():
            open_file(t.output_path)
        else:
            messagebox.showwarning("File Missing", "The downloaded file could not be found on disk.", parent=self)

    def _reveal_task(self, task_id: str) -> None:
        t = self.manager.get_task(task_id)
        if t:
            reveal_in_folder(t.output_path)

    def _confirm_remove(self, task_id: str) -> None:
        t = self.manager.get_task(task_id)
        if not t:
            return
        name = t.filename or t.url
        ans = messagebox.askyesnocancel(
            "Remove Download",
            f"Remove '{name}' from list?\n\nYes = Remove & DELETE file from disk\nNo = Remove from list only\nCancel = Keep",
            parent=self,
        )
        if ans is None:
            return
        self.manager.remove_task(task_id, delete_file=bool(ans))
        self._dirty_structure = True
        self._rebuild_list()

    def _rebuild_list(self) -> None:
        self._dirty_structure = False
        for w in self._cards.values():
            w.frame.destroy()
        self._cards.clear()
        if self._empty_label is not None:
            self._empty_label.destroy()
            self._empty_label = None

        visible = [t for t in self.manager.list_tasks() if self._matches_filter(t)]
        if not visible:
            msg = (
                "No downloads yet.\nClick '+ Add New Download' or copy any direct download link!"
                if not self._search_query and self._active_filter == "All"
                else "No downloads match the current filter."
            )
            self._empty_label = ctk.CTkLabel(
                self.list_frame,
                text=msg,
                text_color=MUTED,
                font=ctk.CTkFont(size=14),
                justify="center",
            )
            self._empty_label.pack(pady=80)
            return

        for task in visible:
            self._cards[task.id] = self._create_task_card(task)

    def _update_sidebar_counts(self, tasks: list[DownloadTask]) -> None:
        counts = {
            "All": len(tasks),
            "Active": sum(
                1 for t in tasks if t.status in {DownloadStatus.DOWNLOADING, DownloadStatus.PROBING, DownloadStatus.MERGING}
            ),
            "Completed": sum(1 for t in tasks if t.status == DownloadStatus.COMPLETED),
            "Paused": sum(
                1 for t in tasks if t.status in {DownloadStatus.PAUSED, DownloadStatus.QUEUED, DownloadStatus.ERROR}
            ),
        }
        for key, label in SIDEBAR_FILTERS:
            cnt = counts.get(key, sum(1 for t in tasks if t.category == key))
            suffix = f" ({cnt})" if cnt > 0 else ""
            self._filter_buttons[key].configure(text=f"  {label}{suffix}")

    def _ui_tick(self) -> None:
        tasks = self.manager.list_tasks()
        visible_ids = {t.id for t in tasks if self._matches_filter(t)}

        if self._dirty_structure or visible_ids != set(self._cards.keys()):
            self._rebuild_list()
        else:
            task_map = {t.id: t for t in tasks}
            for tid, widgets in list(self._cards.items()):
                task = task_map.get(tid)
                if task:
                    self._update_task_card(widgets, task)

        self._update_sidebar_counts(tasks)

        active_count = sum(1 for t in tasks if t.status == DownloadStatus.DOWNLOADING)
        queued_count = sum(1 for t in tasks if t.status == DownloadStatus.QUEUED)
        bridge_txt = "Bridge: ON" if self.api_server else "Bridge: OFF"
        lim = float(self.manager.storage.get_setting("speed_limit_kbps", 0) or 0)
        lim_txt = f"  •  Limit: {int(lim)} KB/s" if lim > 0 else ""
        self.status_left.configure(
            text=f"{len(tasks)} total  •  {active_count} active  •  {queued_count} queued  •  {bridge_txt}{lim_txt}"
        )
        self.status_right.configure(text=f"↓ {format_speed(self.manager.total_speed_bps())}")
        self.after(200, self._ui_tick)

    def _clipboard_tick(self) -> None:
        if bool(self.manager.storage.get_setting("clipboard_monitor", True)):
            try:
                clip = self.clipboard_get().strip()
            except Exception:
                clip = ""
            if clip and clip != self._last_clipboard:
                self._last_clipboard = clip
                if is_valid_url(clip) and (DOWNLOADABLE_EXT_RE.search(clip) or is_streaming_url(clip)):
                    existing = {t.url for t in self.manager.list_tasks()}
                    if clip not in existing:
                        self._detected_url = clip
                        preview = clip if len(clip) <= 72 else clip[:69] + "…"
                        label = "Video link detected" if is_streaming_url(clip) else "Download link detected"
                        self.toast_lbl.configure(text=f"{label}:  {preview}")
                        self.toast_bar.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 8))
        self.after(1200, self._clipboard_tick)

    def _dismiss_toast(self) -> None:
        self._detected_url = None
        self.toast_bar.grid_forget()

    def _download_detected_url(self) -> None:
        url = self._detected_url
        self._dismiss_toast()
        if url:
            self._open_add_dialog(initial_url=url)

    def _on_api_added_bg(self, task_id: str) -> None:
        self._mark_dirty()
        task = self.manager.get_task(task_id)
        if task and self._tray_icon is not None:
            try:
                if self.state() == "withdrawn":
                    self._tray_icon.notify(
                        f"Started: {task.filename or task.url[:60]}",
                        APP_NAME,
                    )
            except Exception:
                pass

    def _make_tray_image(self) -> Image.Image:
        png_path = self._assets_dir / "logo.png"
        if png_path.exists():
            try:
                return Image.open(png_path).convert("RGBA").resize((64, 64))
            except Exception:
                pass
        img = Image.new("RGBA", (64, 64), (15, 23, 42, 255))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((4, 4, 60, 60), radius=12, outline=(56, 189, 248, 255), width=3)
        d.polygon([(20, 30), (44, 30), (32, 46)], fill=(14, 165, 233, 255))
        d.rectangle((27, 14, 37, 32), fill=(56, 189, 248, 255))
        return img

    def _setup_tray(self) -> None:
        if pystray is None:
            return
        try:
            menu = pystray.Menu(
                pystray.MenuItem(
                    "Show Medhat Download Manager",
                    lambda _icon, _item: self.after(0, self._show_from_tray),
                    default=True,
                ),
                pystray.MenuItem(
                    "Add New Download…",
                    lambda _icon, _item: self.after(0, lambda: (self._show_from_tray(), self._open_add_dialog())),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "Resume All",
                    lambda _icon, _item: self.after(0, self.manager.resume_all),
                ),
                pystray.MenuItem(
                    "Pause All",
                    lambda _icon, _item: self.after(0, self.manager.pause_all),
                ),
                pystray.MenuItem(
                    "Open Downloads Folder",
                    lambda _icon, _item: self.after(0, self._open_default_folder),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "Start with Windows",
                    self._toggle_autostart_from_tray,
                    checked=lambda _item: is_autostart_enabled(),
                ),
                pystray.MenuItem(
                    "Exit",
                    lambda _icon, _item: self.after(0, self._quit_app),
                ),
            )
            self._tray_icon = pystray.Icon(
                "MedhatDownloadManager",
                self._make_tray_image(),
                APP_NAME,
                menu,
            )
            threading.Thread(target=self._tray_icon.run, daemon=True).start()
        except Exception:
            self._tray_icon = None

    def _toggle_autostart_from_tray(self, _icon=None, _item=None) -> None:
        new_state = not is_autostart_enabled()
        set_autostart(new_state)
        self.manager.storage.set_setting("start_with_windows", new_state)

    def _show_from_tray(self) -> None:
        if self._is_quitting:
            return
        self.deiconify()
        self.lift()
        try:
            self.focus_force()
        except Exception:
            pass

    def _on_close_button(self) -> None:
        keep_in_tray = bool(self.manager.storage.get_setting("minimize_to_tray", True))
        if keep_in_tray and self._tray_icon is not None:
            self.withdraw()
            if not self._tray_notice_shown:
                self._tray_notice_shown = True
                try:
                    self._tray_icon.notify(
                        "Still running in System Tray to catch browser downloads.",
                        APP_NAME,
                    )
                except Exception:
                    pass
            return
        self._quit_app()

    def _quit_app(self) -> None:
        if self._is_quitting:
            return
        self._is_quitting = True
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
            self._tray_icon = None
        if self.api_server:
            self.api_server.stop()
        self.manager.shutdown(wait_timeout=4.0)
        self.destroy()
