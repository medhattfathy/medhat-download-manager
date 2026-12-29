"""Dialogs for Medhat Download Manager (Add URL, Details & Segments, Settings)."""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Callable, Optional

import customtkinter as ctk

from core.engine import DownloadManager, probe_url
from core.media_engine import (
    MEDIA_QUALITY_OPTIONS,
    format_duration,
    is_streaming_url,
    probe_media,
)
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

ACCENT = "#0ea5e9"
ACCENT_HOVER = "#0284c7"
SUCCESS = "#10b981"
WARNING = "#f59e0b"
DANGER = "#ef4444"
PANEL_BG = ("#f1f5f9", "#1e293b")
CARD_BG = ("#ffffff", "#0f172a")
MUTED = ("#475569", "#94a3b8")


class AddDownloadDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent: ctk.CTk,
        manager: DownloadManager,
        initial_url: str = "",
        on_added: Optional[Callable[[DownloadTask], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.on_added = on_added
        self.title("Add New Download — Medhat Download Manager")
        self.geometry("620x520")
        self.minsize(560, 480)
        self.resizable(True, False)
        self.transient(parent)
        self.grab_set()

        settings = manager.storage.get_all_settings()

        self.grid_columnconfigure(0, weight=1)
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=22, pady=18)
        container.grid_columnconfigure(1, weight=1)

        # Header
        ctk.CTkLabel(
            container,
            text="Add New Download",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))

        # URL
        ctk.CTkLabel(container, text="URL:", font=ctk.CTkFont(weight="bold")).grid(
            row=1, column=0, sticky="w", pady=6, padx=(0, 10)
        )
        self.url_var = tk.StringVar(value=initial_url)
        self.url_entry = ctk.CTkEntry(
            container,
            textvariable=self.url_var,
            placeholder_text="https://example.com/file.zip",
            height=36,
        )
        self.url_entry.grid(row=1, column=1, sticky="ew", pady=6)
        self.probe_btn = ctk.CTkButton(
            container,
            text="Fetch Info",
            width=96,
            height=36,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            command=self._start_probe,
        )
        self.probe_btn.grid(row=1, column=2, padx=(8, 0), pady=6)

        # Probe info badge
        self.info_label = ctk.CTkLabel(
            container,
            text="Paste an HTTP/HTTPS URL and click Fetch Info (or press Start).",
            text_color=MUTED,
            font=ctk.CTkFont(size=12),
            anchor="w",
        )
        self.info_label.grid(row=2, column=1, columnspan=2, sticky="ew", pady=(0, 8))

        # Filename
        ctk.CTkLabel(container, text="File name:", font=ctk.CTkFont(weight="bold")).grid(
            row=3, column=0, sticky="w", pady=6, padx=(0, 10)
        )
        self.filename_var = tk.StringVar(value="")
        ctk.CTkEntry(
            container,
            textvariable=self.filename_var,
            placeholder_text="Auto-detect from server",
            height=34,
        ).grid(row=3, column=1, columnspan=2, sticky="ew", pady=6)

        # Save dir
        ctk.CTkLabel(container, text="Save to:", font=ctk.CTkFont(weight="bold")).grid(
            row=4, column=0, sticky="w", pady=6, padx=(0, 10)
        )
        self.dir_var = tk.StringVar(value=str(settings["default_save_dir"]))
        ctk.CTkEntry(container, textvariable=self.dir_var, height=34).grid(
            row=4, column=1, sticky="ew", pady=6
        )
        ctk.CTkButton(
            container,
            text="Browse…",
            width=96,
            height=34,
            fg_color=("gray75", "#334155"),
            hover_color=("gray65", "#475569"),
            text_color=("#0f172a", "#f8fafc"),
            command=self._browse_dir,
        ).grid(row=4, column=2, padx=(8, 0), pady=6)

        # Connections slider
        ctk.CTkLabel(container, text="Connections:", font=ctk.CTkFont(weight="bold")).grid(
            row=5, column=0, sticky="w", pady=8, padx=(0, 10)
        )
        conn_row = ctk.CTkFrame(container, fg_color="transparent")
        conn_row.grid(row=5, column=1, columnspan=2, sticky="ew", pady=8)
        conn_row.grid_columnconfigure(0, weight=1)
        self.conn_var = tk.IntVar(value=int(settings["default_connections"]))
        self.conn_val_lbl = ctk.CTkLabel(
            conn_row, text=f"{self.conn_var.get()} segments", width=90, anchor="e"
        )
        self.conn_slider = ctk.CTkSlider(
            conn_row,
            from_=1,
            to=16,
            number_of_steps=15,
            variable=self.conn_var,
            command=lambda v: self.conn_val_lbl.configure(text=f"{int(round(v))} segments"),
            button_color=ACCENT,
            progress_color=ACCENT,
        )
        self.conn_slider.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.conn_val_lbl.grid(row=0, column=1)

        # Per-download speed limit
        ctk.CTkLabel(container, text="Speed limit:", font=ctk.CTkFont(weight="bold")).grid(
            row=6, column=0, sticky="w", pady=6, padx=(0, 10)
        )
        limit_row = ctk.CTkFrame(container, fg_color="transparent")
        limit_row.grid(row=6, column=1, columnspan=2, sticky="w", pady=6)
        self.limit_var = tk.StringVar(value="0")
        ctk.CTkEntry(limit_row, textvariable=self.limit_var, width=110, height=32).pack(
            side="left"
        )
        ctk.CTkLabel(limit_row, text="KB/s (0 = unlimited)", text_color=MUTED).pack(
            side="left", padx=(8, 0)
        )

        # Video/audio quality selector (used for YouTube & streaming links)
        self.quality_lbl = ctk.CTkLabel(container, text="Video quality:", font=ctk.CTkFont(weight="bold"))
        self.quality_lbl.grid(row=7, column=0, sticky="w", pady=6, padx=(0, 10))
        self.quality_var = tk.StringVar(value="Best Quality (MP4)")
        self.quality_menu = ctk.CTkOptionMenu(
            container,
            values=list(MEDIA_QUALITY_OPTIONS.keys()),
            variable=self.quality_var,
            width=220,
            height=32,
            fg_color=("gray75", "#334155"),
            button_color=ACCENT,
            text_color=("#0f172a", "#f8fafc"),
        )
        self.quality_menu.grid(row=7, column=1, columnspan=2, sticky="w", pady=6)
        self.url_var.trace_add("write", lambda *_: self._update_quality_visibility())
        self._update_quality_visibility()

        # Start immediately checkbox
        self.start_now_var = tk.BooleanVar(value=bool(settings.get("auto_start", True)))
        ctk.CTkCheckBox(
            container,
            text="Start download immediately",
            variable=self.start_now_var,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
        ).grid(row=8, column=1, columnspan=2, sticky="w", pady=(10, 6))

        # Action buttons
        btn_row = ctk.CTkFrame(container, fg_color="transparent")
        btn_row.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(16, 0))
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            width=100,
            height=38,
            fg_color="transparent",
            border_width=1,
            border_color=("gray65", "#475569"),
            text_color=("#0f172a", "#f8fafc"),
            command=self.destroy,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            btn_row,
            text="Add to Queue",
            width=125,
            height=38,
            fg_color=("gray75", "#334155"),
            hover_color=("gray65", "#475569"),
            text_color=("#0f172a", "#f8fafc"),
            command=lambda: self._submit(force_start=False),
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            btn_row,
            text="Start Download",
            width=145,
            height=38,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(weight="bold"),
            command=lambda: self._submit(force_start=True),
        ).pack(side="right")

        self.url_entry.focus_set()
        if initial_url and is_valid_url(initial_url):
            self.after(150, self._start_probe)

    def _browse_dir(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get() or str(Path.home()))
        if chosen:
            self.dir_var.set(chosen)

    def _update_quality_visibility(self) -> None:
        url = self.url_var.get().strip()
        is_media = is_streaming_url(url)
        if is_media:
            self.quality_lbl.grid()
            self.quality_menu.grid()
        else:
            self.quality_lbl.grid_remove()
            self.quality_menu.grid_remove()

    def _start_probe(self) -> None:
        url = self.url_var.get().strip()
        if not is_valid_url(url):
            self.info_label.configure(
                text="Please enter a valid http:// or https:// URL.", text_color=DANGER
            )
            return
        self._update_quality_visibility()
        media_mode = is_streaming_url(url)
        self.probe_btn.configure(state="disabled", text="Checking…")
        self.info_label.configure(
            text="Extracting video info (yt-dlp)…" if media_mode else "Contacting server…",
            text_color=MUTED,
        )

        def worker() -> None:
            try:
                if media_mode:
                    info = probe_media(url)
                else:
                    info = probe_url(url, user_agent=self.manager.get_user_agent())
                    ctype_lower = str(info.get("content_type") or "").lower()
                    if "text/html" in ctype_lower or "application/xhtml" in ctype_lower:
                        # Try extracting video stream from arbitrary webpage via yt-dlp
                        try:
                            info = probe_media(url)
                        except Exception:
                            pass
                self.after(0, lambda: self._on_probe_ok(info))
            except Exception as exc:
                msg = str(exc)
                self.after(0, lambda: self._on_probe_err(msg))

        threading.Thread(target=worker, daemon=True).start()

    def _on_probe_ok(self, info: dict) -> None:
        if not self.winfo_exists():
            return
        self.probe_btn.configure(state="normal", text="Fetch Info")
        if not self.filename_var.get().strip() and info.get("filename"):
            self.filename_var.set(info["filename"])
        if info.get("is_media"):
            self.quality_lbl.grid()
            self.quality_menu.grid()
            dur = format_duration(int(info.get("duration") or 0))
            uploader = info.get("uploader") or "Video"
            heights = info.get("heights") or []
            max_h = f"up to {heights[0]}p" if heights else "auto quality"
            ff_txt = "MP4/MP3 ready" if info.get("has_ffmpeg") else "progressive stream"
            self.info_label.configure(
                text=f"✓ {uploader}  •  {dur}  •  {max_h}  •  {ff_txt}",
                text_color=SUCCESS,
            )
            return
        size_txt = format_bytes(info.get("total_size", -1))
        range_txt = "✓ Resumable (Multi-connection)" if info.get("supports_range") else "Single stream only"
        ctype = info.get("content_type", "").split(";")[0].strip() or "unknown"
        self.info_label.configure(
            text=f"Size: {size_txt}  •  {range_txt}  •  Type: {ctype}",
            text_color=SUCCESS if info.get("supports_range") else WARNING,
        )

    def _on_probe_err(self, msg: str) -> None:
        if not self.winfo_exists():
            return
        self.probe_btn.configure(state="normal", text="Fetch Info")
        short = msg if len(msg) < 110 else msg[:107] + "…"
        self.info_label.configure(text=f"Probe failed: {short}", text_color=DANGER)

    def _submit(self, force_start: bool) -> None:
        url = self.url_var.get().strip()
        if not is_valid_url(url):
            messagebox.showerror("Invalid URL", "Please enter a valid http:// or https:// URL.", parent=self)
            return
        try:
            limit_kbps = max(0.0, float(self.limit_var.get().strip() or "0"))
        except ValueError:
            messagebox.showerror("Invalid Speed Limit", "Speed limit must be a number (KB/s).", parent=self)
            return
        start_now = force_start or self.start_now_var.get()
        media_mode = is_streaming_url(url)
        media_preset = MEDIA_QUALITY_OPTIONS.get(self.quality_var.get(), "best")
        try:
            task = self.manager.add_download(
                url=url,
                save_dir=self.dir_var.get().strip() or None,
                filename=self.filename_var.get().strip() or None,
                connections=int(round(self.conn_var.get())),
                speed_limit_kbps=limit_kbps,
                start_now=start_now,
                is_media=media_mode,
                media_format=media_preset,
            )
            if self.on_added:
                self.on_added(task)
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Error", str(exc), parent=self)


class TaskDetailsDialog(ctk.CTkToplevel):
    """Live segment map & metadata viewer for a single download task."""

    def __init__(self, parent: ctk.CTk, manager: DownloadManager, task_id: str) -> None:
        super().__init__(parent)
        self.manager = manager
        self.task_id = task_id
        self.title("Download Details — Medhat Download Manager")
        self.geometry("680x540")
        self.minsize(580, 480)
        self.transient(parent)

        container = ctk.CTkFrame(self, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=20, pady=16)

        self.name_lbl = ctk.CTkLabel(
            container, text="", font=ctk.CTkFont(size=18, weight="bold"), anchor="w"
        )
        self.name_lbl.pack(fill="x")
        self.status_lbl = ctk.CTkLabel(
            container, text="", text_color=MUTED, anchor="w", justify="left", wraplength=620
        )
        self.status_lbl.pack(fill="x", pady=(2, 10))

        # Overall bar
        self.overall_bar = ctk.CTkProgressBar(container, height=14, progress_color=ACCENT)
        self.overall_bar.pack(fill="x", pady=(0, 6))
        self.stats_lbl = ctk.CTkLabel(container, text="", font=ctk.CTkFont(size=12), anchor="w")
        self.stats_lbl.pack(fill="x", pady=(0, 12))

        # Visual segment map (Canvas)
        seg_header = ctk.CTkFrame(container, fg_color="transparent")
        seg_header.pack(fill="x")
        ctk.CTkLabel(
            seg_header,
            text="Connection Segments Map",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(side="left")
        self.seg_count_lbl = ctk.CTkLabel(seg_header, text="", text_color=MUTED, font=ctk.CTkFont(size=12))
        self.seg_count_lbl.pack(side="right")

        self.map_canvas = tk.Canvas(
            container,
            height=42,
            bg="#0f172a" if ctk.get_appearance_mode().lower() == "dark" else "#e2e8f0",
            highlightthickness=1,
            highlightbackground="#334155",
        )
        self.map_canvas.pack(fill="x", pady=(6, 12))

        # Per-segment scroll table
        self.seg_scroll = ctk.CTkScrollableFrame(container, height=145, fg_color=PANEL_BG)
        self.seg_scroll.pack(fill="both", expand=True, pady=(0, 12))
        self._seg_labels: dict[int, ctk.CTkLabel] = {}

        # Metadata box
        meta = ctk.CTkFrame(container, fg_color=PANEL_BG, corner_radius=8)
        meta.pack(fill="x", pady=(0, 10))
        self.url_lbl = ctk.CTkLabel(meta, text="", anchor="w", font=ctk.CTkFont(size=11), text_color=MUTED)
        self.url_lbl.pack(fill="x", padx=10, pady=(6, 2))
        self.path_lbl = ctk.CTkLabel(meta, text="", anchor="w", font=ctk.CTkFont(size=11), text_color=MUTED)
        self.path_lbl.pack(fill="x", padx=10, pady=2)
        sha_row = ctk.CTkFrame(meta, fg_color="transparent")
        sha_row.pack(fill="x", padx=10, pady=(2, 6))
        self.sha_lbl = ctk.CTkLabel(sha_row, text="SHA-256: —", anchor="w", font=ctk.CTkFont(size=11))
        self.sha_lbl.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            sha_row, text="Copy", width=60, height=24, command=self._copy_sha
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            sha_row, text="Verify", width=64, height=24, fg_color=ACCENT, hover_color=ACCENT_HOVER, command=self._verify_sha
        ).pack(side="right")

        # Speed limit + bottom actions
        bottom = ctk.CTkFrame(container, fg_color="transparent")
        bottom.pack(fill="x")
        ctk.CTkLabel(bottom, text="Limit (KB/s):").pack(side="left")
        task = self.manager.get_task(self.task_id)
        init_limit = str(int(task.speed_limit_bps // 1024)) if task else "0"
        self.limit_var = tk.StringVar(value=init_limit)
        ctk.CTkEntry(bottom, textvariable=self.limit_var, width=76, height=30).pack(side="left", padx=6)
        ctk.CTkButton(bottom, text="Apply", width=64, height=30, command=self._apply_limit).pack(side="left")

        ctk.CTkButton(bottom, text="Close", width=80, height=30, command=self.destroy).pack(side="right")
        ctk.CTkButton(
            bottom,
            text="Open Folder",
            width=100,
            height=30,
            fg_color=("gray75", "#334155"),
            text_color=("#0f172a", "#f8fafc"),
            command=self._open_folder,
        ).pack(side="right", padx=6)
        ctk.CTkButton(
            bottom,
            text="Open File",
            width=90,
            height=30,
            fg_color=SUCCESS,
            command=self._open_file,
        ).pack(side="right")

        self._refresh()

    def _apply_limit(self) -> None:
        try:
            kbps = max(0.0, float(self.limit_var.get().strip() or "0"))
            self.manager.set_task_speed_limit_kbps(self.task_id, kbps)
        except ValueError:
            messagebox.showerror("Invalid Value", "Enter a valid number in KB/s.", parent=self)

    def _copy_sha(self) -> None:
        t = self.manager.get_task(self.task_id)
        if t and t.sha256:
            self.clipboard_clear()
            self.clipboard_append(t.sha256)

    def _verify_sha(self) -> None:
        self.sha_lbl.configure(text="SHA-256: Calculating…")

        def run() -> None:
            digest = self.manager.verify_task_sha256(self.task_id)
            self.after(
                0,
                lambda: self.sha_lbl.configure(
                    text=f"SHA-256: {digest}" if digest else "SHA-256: File not ready"
                )
                if self.winfo_exists()
                else None,
            )

        threading.Thread(target=run, daemon=True).start()

    def _open_file(self) -> None:
        t = self.manager.get_task(self.task_id)
        if t and t.status == DownloadStatus.COMPLETED:
            open_file(t.output_path)

    def _open_folder(self) -> None:
        t = self.manager.get_task(self.task_id)
        if t:
            reveal_in_folder(t.output_path)

    def _draw_segment_map(self, task: DownloadTask) -> None:
        c = self.map_canvas
        c.delete("all")
        w = max(10, c.winfo_width())
        h = max(10, c.winfo_height())
        if task.status == DownloadStatus.COMPLETED:
            c.create_rectangle(0, 0, w, h, fill=SUCCESS, outline="")
            c.create_text(w / 2, h / 2, text="100% Complete", fill="#ffffff", font=("Segoe UI", 10, "bold"))
            return
        if not task.segments or task.total_size <= 0:
            c.create_text(w / 2, h / 2, text="Waiting for segment map…", fill="#94a3b8", font=("Segoe UI", 10))
            return

        total = float(task.total_size)
        palette = ["#0ea5e9", "#38bdf8", "#0284c7", "#06b6d4", "#22d3ee", "#14b8a6"]
        for seg in sorted(task.segments, key=lambda s: s.start):
            x0 = (seg.start / total) * w
            x1 = ((seg.end + 1) / total) * w if seg.end >= 0 else w
            # Background slot
            c.create_rectangle(x0, 0, x1, h, fill="#1e293b", outline="#0f172a")
            if seg.downloaded > 0:
                fill_x = x0 + (seg.downloaded / total) * w
                color = SUCCESS if seg.done else palette[seg.index % len(palette)]
                c.create_rectangle(x0, 2, min(x1, fill_x), h - 2, fill=color, outline="")

    def _refresh(self) -> None:
        if not self.winfo_exists():
            return
        task = self.manager.get_task(self.task_id)
        if not task:
            self.destroy()
            return

        self.name_lbl.configure(text=task.filename or "Pending filename…")
        status_text = task.status.value.capitalize()
        if task.error_msg:
            status_text += f" — {task.error_msg}"
        self.status_lbl.configure(text=f"Status: {status_text}  •  Category: {task.category}")
        self.overall_bar.set(task.progress / 100.0)
        self.stats_lbl.configure(
            text=(
                f"{task.progress:.1f}%  •  {format_bytes(task.downloaded)} / {format_bytes(task.total_size)}"
                f"  •  Speed: {format_speed(task.speed_bps)}  •  ETA: {format_eta(task.eta_seconds)}"
            )
        )
        self.seg_count_lbl.configure(
            text=f"{len(task.segments)} segment(s) • {'Resumable' if task.supports_range else 'Single stream'}"
        )
        self._draw_segment_map(task)

        # Update segment table lines
        for seg in sorted(task.segments, key=lambda s: s.index):
            if seg.index not in self._seg_labels:
                lbl = ctk.CTkLabel(
                    self.seg_scroll,
                    text="",
                    anchor="w",
                    font=ctk.CTkFont(family="Consolas", size=11),
                )
                lbl.pack(fill="x", padx=6, pady=1)
                self._seg_labels[seg.index] = lbl
            state = "Done" if seg.done else ("Active" if task.status == DownloadStatus.DOWNLOADING else "Paused")
            end_str = str(seg.end) if seg.end >= 0 else "EOF"
            self._seg_labels[seg.index].configure(
                text=(
                    f"#{seg.index + 1:02d}  [{seg.start:>10} – {end_str:>10}]  "
                    f"{seg.progress:5.1f}%  {format_bytes(seg.downloaded):>10}  "
                    f"{format_speed(seg.speed_bps):>11}  {state}"
                )
            )

        url_show = task.url if len(task.url) <= 85 else task.url[:82] + "…"
        self.url_lbl.configure(text=f"URL: {url_show}")
        self.path_lbl.configure(text=f"File: {task.output_path}")
        if task.sha256:
            self.sha_lbl.configure(text=f"SHA-256: {task.sha256}")

        self.after(200, self._refresh)


class SettingsDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent: ctk.CTk,
        manager: DownloadManager,
        on_saved: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.on_saved = on_saved
        self.title("Settings — Medhat Download Manager")
        self.geometry("560x570")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        s = manager.storage.get_all_settings()

        wrap = ctk.CTkFrame(self, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=22, pady=18)
        wrap.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(wrap, text="Settings", font=ctk.CTkFont(size=20, weight="bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 12)
        )

        # Save dir
        ctk.CTkLabel(wrap, text="Default folder:").grid(row=1, column=0, sticky="w", pady=7, padx=(0, 10))
        self.dir_var = tk.StringVar(value=str(s["default_save_dir"]))
        ctk.CTkEntry(wrap, textvariable=self.dir_var, height=34).grid(row=1, column=1, sticky="ew", pady=7)
        ctk.CTkButton(wrap, text="Browse", width=80, height=34, command=self._browse).grid(
            row=1, column=2, padx=(8, 0), pady=7
        )

        # Connections
        ctk.CTkLabel(wrap, text="Default connections:").grid(row=2, column=0, sticky="w", pady=7, padx=(0, 10))
        self.conn_var = tk.IntVar(value=int(s["default_connections"]))
        conn_f = ctk.CTkFrame(wrap, fg_color="transparent")
        conn_f.grid(row=2, column=1, columnspan=2, sticky="ew", pady=7)
        conn_f.grid_columnconfigure(0, weight=1)
        self.conn_lbl = ctk.CTkLabel(conn_f, text=f"{self.conn_var.get()}", width=34)
        ctk.CTkSlider(
            conn_f,
            from_=1,
            to=16,
            number_of_steps=15,
            variable=self.conn_var,
            command=lambda v: self.conn_lbl.configure(text=str(int(round(v)))),
            button_color=ACCENT,
            progress_color=ACCENT,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.conn_lbl.grid(row=0, column=1)

        # Max concurrent
        ctk.CTkLabel(wrap, text="Max active downloads:").grid(row=3, column=0, sticky="w", pady=7, padx=(0, 10))
        self.conc_var = tk.StringVar(value=str(int(s["max_concurrent"])))
        ctk.CTkOptionMenu(
            wrap,
            values=[str(i) for i in range(1, 9)],
            variable=self.conc_var,
            width=100,
        ).grid(row=3, column=1, sticky="w", pady=7)

        # Global speed limit
        ctk.CTkLabel(wrap, text="Global speed limit:").grid(row=4, column=0, sticky="w", pady=7, padx=(0, 10))
        lim_f = ctk.CTkFrame(wrap, fg_color="transparent")
        lim_f.grid(row=4, column=1, columnspan=2, sticky="w", pady=7)
        self.limit_var = tk.StringVar(value=str(int(float(s.get("speed_limit_kbps", 0)))))
        ctk.CTkEntry(lim_f, textvariable=self.limit_var, width=100, height=32).pack(side="left")
        ctk.CTkLabel(lim_f, text="KB/s (0 = unlimited)", text_color=MUTED).pack(side="left", padx=8)

        # Toggles
        self.clip_var = tk.BooleanVar(value=bool(s.get("clipboard_monitor", True)))
        ctk.CTkCheckBox(
            wrap, text="Monitor clipboard for direct download URLs", variable=self.clip_var, fg_color=ACCENT
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(10, 4))

        self.open_folder_var = tk.BooleanVar(value=bool(s.get("auto_open_folder", False)))
        ctk.CTkCheckBox(
            wrap, text="Open containing folder when download completes", variable=self.open_folder_var, fg_color=ACCENT
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=4)

        self.tray_var = tk.BooleanVar(value=bool(s.get("minimize_to_tray", True)))
        ctk.CTkCheckBox(
            wrap,
            text="Keep running in System Tray when closing window",
            variable=self.tray_var,
            fg_color=ACCENT,
        ).grid(row=7, column=0, columnspan=3, sticky="w", pady=4)

        self.startup_var = tk.BooleanVar(value=is_autostart_enabled())
        ctk.CTkCheckBox(
            wrap,
            text="Start automatically with Windows (minimized in tray)",
            variable=self.startup_var,
            fg_color=ACCENT,
        ).grid(row=8, column=0, columnspan=3, sticky="w", pady=4)

        # Browser integration box
        bridge = ctk.CTkFrame(wrap, fg_color=PANEL_BG, corner_radius=8)
        bridge.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(14, 6))
        self.api_var = tk.BooleanVar(value=bool(s.get("browser_api_enabled", True)))
        ctk.CTkCheckBox(
            bridge,
            text=f"Enable Browser Extension Bridge (127.0.0.1:{s.get('browser_api_port', 17890)})",
            variable=self.api_var,
            fg_color=ACCENT,
        ).pack(anchor="w", padx=12, pady=(10, 6))

        tok_row = ctk.CTkFrame(bridge, fg_color="transparent")
        tok_row.pack(fill="x", padx=12, pady=(0, 10))
        ctk.CTkLabel(tok_row, text="API Token:", font=ctk.CTkFont(size=12)).pack(side="left")
        self.token_val = str(s.get("browser_api_token", ""))
        tok_entry = ctk.CTkEntry(tok_row, height=28, font=ctk.CTkFont(family="Consolas", size=11))
        tok_entry.insert(0, self.token_val)
        tok_entry.configure(state="readonly")
        tok_entry.pack(side="left", fill="x", expand=True, padx=8)
        ctk.CTkButton(tok_row, text="Copy", width=64, height=28, command=self._copy_token).pack(side="right")

        # Buttons
        btns = ctk.CTkFrame(wrap, fg_color="transparent")
        btns.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(16, 0))
        ctk.CTkButton(btns, text="Cancel", width=95, height=36, fg_color="transparent", border_width=1, border_color=("gray65", "#475569"), text_color=("#0f172a", "#f8fafc"), command=self.destroy).pack(side="right", padx=(8, 0))
        ctk.CTkButton(btns, text="Save Settings", width=130, height=36, fg_color=ACCENT, hover_color=ACCENT_HOVER, font=ctk.CTkFont(weight="bold"), command=self._save).pack(side="right")

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get() or str(Path.home()))
        if chosen:
            self.dir_var.set(chosen)

    def _copy_token(self) -> None:
        self.clipboard_clear()
        self.clipboard_append(self.token_val)

    def _save(self) -> None:
        try:
            limit_kbps = max(0.0, float(self.limit_var.get().strip() or "0"))
        except ValueError:
            messagebox.showerror("Invalid Value", "Speed limit must be a number.", parent=self)
            return
        self.manager.storage.update_settings(
            {
                "default_save_dir": self.dir_var.get().strip() or str(Path.home() / "Downloads" / "MedhatDM"),
                "default_connections": int(round(self.conn_var.get())),
                "max_concurrent": int(self.conc_var.get()),
                "speed_limit_kbps": limit_kbps,
                "clipboard_monitor": bool(self.clip_var.get()),
                "auto_open_folder": bool(self.open_folder_var.get()),
                "browser_api_enabled": bool(self.api_var.get()),
                "minimize_to_tray": bool(self.tray_var.get()),
                "start_with_windows": bool(self.startup_var.get()),
            }
        )
        set_autostart(bool(self.startup_var.get()))
        self.manager.set_global_speed_limit_kbps(limit_kbps)
        if self.on_saved:
            self.on_saved()
        self.destroy()
