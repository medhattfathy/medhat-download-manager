"""SQLite persistence layer for Medhat Download Manager."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, List, Optional

from .models import DownloadStatus, DownloadTask, SegmentState


DEFAULT_SETTINGS: dict[str, Any] = {
    "default_save_dir": str(Path.home() / "Downloads" / "MedhatDM"),
    "default_connections": 8,
    "max_concurrent": 3,
    "speed_limit_kbps": 0,  # 0 = unlimited
    "clipboard_monitor": True,
    "auto_start": True,
    "auto_open_folder": False,
    "theme": "dark",
    "browser_api_enabled": True,
    "browser_api_port": 17890,
    "browser_api_token": "",
    "user_agent": "MedhatDownloadManager/1.0 (+https://local.medhat.dm)",
    "minimize_to_tray": True,
    "start_with_windows": True,
}


def default_db_path() -> Path:
    base = Path.home() / ".medhat_dm"
    base.mkdir(parents=True, exist_ok=True)
    return base / "medhat_dm.db"


class Storage:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS downloads (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    final_url TEXT NOT NULL DEFAULT '',
                    save_dir TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    total_size INTEGER NOT NULL DEFAULT -1,
                    downloaded INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'queued',
                    supports_range INTEGER NOT NULL DEFAULT 0,
                    connections INTEGER NOT NULL DEFAULT 8,
                    segments_json TEXT NOT NULL DEFAULT '[]',
                    category TEXT NOT NULL DEFAULT 'Other',
                    created_at REAL NOT NULL,
                    completed_at REAL,
                    error_msg TEXT NOT NULL DEFAULT '',
                    content_type TEXT NOT NULL DEFAULT '',
                    etag TEXT NOT NULL DEFAULT '',
                    last_modified TEXT NOT NULL DEFAULT '',
                    speed_limit_bps INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL DEFAULT '',
                    headers_json TEXT NOT NULL DEFAULT '{}',
                    is_media INTEGER NOT NULL DEFAULT 0,
                    media_format TEXT NOT NULL DEFAULT 'best'
                )
                """
            )
            # Safe schema migration for existing databases
            existing_cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(downloads)").fetchall()
            }
            if "is_media" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE downloads ADD COLUMN is_media INTEGER NOT NULL DEFAULT 0"
                )
            if "media_format" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE downloads ADD COLUMN media_format TEXT NOT NULL DEFAULT 'best'"
                )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def save_task(self, task: DownloadTask) -> None:
        segments_json = json.dumps([s.to_dict() for s in task.segments])
        headers_json = json.dumps(task.headers or {})
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO downloads (
                    id, url, final_url, save_dir, filename, total_size, downloaded,
                    status, supports_range, connections, segments_json, category,
                    created_at, completed_at, error_msg, content_type, etag,
                    last_modified, speed_limit_bps, sha256, headers_json,
                    is_media, media_format
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    url=excluded.url,
                    final_url=excluded.final_url,
                    save_dir=excluded.save_dir,
                    filename=excluded.filename,
                    total_size=excluded.total_size,
                    downloaded=excluded.downloaded,
                    status=excluded.status,
                    supports_range=excluded.supports_range,
                    connections=excluded.connections,
                    segments_json=excluded.segments_json,
                    category=excluded.category,
                    completed_at=excluded.completed_at,
                    error_msg=excluded.error_msg,
                    content_type=excluded.content_type,
                    etag=excluded.etag,
                    last_modified=excluded.last_modified,
                    speed_limit_bps=excluded.speed_limit_bps,
                    sha256=excluded.sha256,
                    headers_json=excluded.headers_json,
                    is_media=excluded.is_media,
                    media_format=excluded.media_format
                """,
                (
                    task.id,
                    task.url,
                    task.final_url,
                    task.save_dir,
                    task.filename,
                    int(task.total_size),
                    int(task.downloaded),
                    task.status.value,
                    1 if task.supports_range else 0,
                    int(task.connections),
                    segments_json,
                    task.category,
                    float(task.created_at),
                    float(task.completed_at) if task.completed_at is not None else None,
                    task.error_msg,
                    task.content_type,
                    task.etag,
                    task.last_modified,
                    int(task.speed_limit_bps),
                    task.sha256,
                    headers_json,
                    1 if task.is_media else 0,
                    task.media_format or "best",
                ),
            )
            self._conn.commit()

    def delete_task(self, task_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM downloads WHERE id = ?", (task_id,))
            self._conn.commit()

    def load_all_tasks(self) -> List[DownloadTask]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC"
            ).fetchall()
        tasks: List[DownloadTask] = []
        for row in rows:
            status = DownloadStatus(row["status"])
            if status in {
                DownloadStatus.DOWNLOADING,
                DownloadStatus.PROBING,
                DownloadStatus.MERGING,
            }:
                status = DownloadStatus.PAUSED
            try:
                raw_segments = json.loads(row["segments_json"] or "[]")
                segments = [SegmentState.from_dict(s) for s in raw_segments]
            except Exception:
                segments = []
            try:
                headers = json.loads(row["headers_json"] or "{}")
            except Exception:
                headers = {}
            task = DownloadTask(
                id=row["id"],
                url=row["url"],
                final_url=row["final_url"],
                save_dir=row["save_dir"],
                filename=row["filename"],
                total_size=int(row["total_size"]),
                downloaded=int(row["downloaded"]),
                status=status,
                supports_range=bool(row["supports_range"]),
                connections=int(row["connections"]),
                segments=segments,
                category=row["category"],
                created_at=float(row["created_at"]),
                completed_at=float(row["completed_at"]) if row["completed_at"] is not None else None,
                error_msg=row["error_msg"],
                content_type=row["content_type"],
                etag=row["etag"],
                last_modified=row["last_modified"],
                speed_limit_bps=int(row["speed_limit_bps"]),
                sha256=row["sha256"],
                headers=headers,
                is_media=bool(row["is_media"]) if "is_media" in row.keys() else False,
                media_format=str(row["media_format"]) if "media_format" in row.keys() and row["media_format"] else "best",
            )
            for seg in task.segments:
                seg.speed_bps = 0.0
            tasks.append(task)
        return tasks

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM settings WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return DEFAULT_SETTINGS.get(key, default)
        try:
            return json.loads(row["value_json"])
        except Exception:
            return DEFAULT_SETTINGS.get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO settings (key, value_json) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json
                """,
                (key, json.dumps(value)),
            )
            self._conn.commit()

    def get_all_settings(self) -> dict[str, Any]:
        result = dict(DEFAULT_SETTINGS)
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM settings").fetchall()
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except Exception:
                pass
        return result

    def update_settings(self, updates: dict[str, Any]) -> None:
        with self._lock:
            for k, v in updates.items():
                self._conn.execute(
                    """
                    INSERT INTO settings (key, value_json) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json
                    """,
                    (k, json.dumps(v)),
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
