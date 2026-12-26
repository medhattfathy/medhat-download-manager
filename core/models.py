"""Core data models for Medhat Download Manager."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import List, Optional
import time
import uuid


class DownloadStatus(str, Enum):
    QUEUED = "queued"
    PROBING = "probing"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    MERGING = "merging"
    COMPLETED = "completed"
    ERROR = "error"


CATEGORY_EXTENSIONS: dict[str, set[str]] = {
    "Programs": {".exe", ".msi", ".msix", ".appx", ".dmg", ".pkg", ".deb", ".rpm", ".apk", ".bat", ".ps1"},
    "Video": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".ts", ".3gp"},
    "Music": {".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".wma", ".opus"},
    "Compressed": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".cab"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".md", ".rtf", ".epub"},
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".ico", ".tiff", ".psd"},
}


def detect_category(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    for category, exts in CATEGORY_EXTENSIONS.items():
        if ext in exts:
            return category
    return "Other"


@dataclass
class SegmentState:
    index: int
    start: int
    end: int  # inclusive; -1 means unknown end (single-stream)
    downloaded: int = 0
    done: bool = False
    speed_bps: float = 0.0

    @property
    def total(self) -> int:
        if self.end < 0:
            return -1
        return max(0, self.end - self.start + 1)

    @property
    def current_pos(self) -> int:
        return self.start + self.downloaded

    @property
    def remaining(self) -> int:
        if self.end < 0:
            return -1
        return max(0, self.total - self.downloaded)

    @property
    def progress(self) -> float:
        total = self.total
        if total <= 0:
            return 100.0 if self.done else 0.0
        return min(100.0, (self.downloaded / total) * 100.0)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "SegmentState":
        return cls(
            index=int(data["index"]),
            start=int(data["start"]),
            end=int(data["end"]),
            downloaded=int(data.get("downloaded", 0)),
            done=bool(data.get("done", False)),
            speed_bps=float(data.get("speed_bps", 0.0)),
        )


@dataclass
class DownloadTask:
    url: str
    save_dir: str
    filename: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    final_url: str = ""
    total_size: int = -1  # -1 if unknown
    downloaded: int = 0
    status: DownloadStatus = DownloadStatus.QUEUED
    speed_bps: float = 0.0
    eta_seconds: Optional[float] = None
    supports_range: bool = False
    connections: int = 8
    segments: List[SegmentState] = field(default_factory=list)
    category: str = "Other"
    created_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
    error_msg: str = ""
    content_type: str = ""
    etag: str = ""
    last_modified: str = ""
    speed_limit_bps: int = 0  # 0 = unlimited
    sha256: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    is_media: bool = False
    media_format: str = "best"

    @property
    def progress(self) -> float:
        if self.status == DownloadStatus.COMPLETED:
            return 100.0
        if self.total_size <= 0:
            return 0.0
        return min(100.0, (self.downloaded / self.total_size) * 100.0)

    @property
    def output_path(self) -> Path:
        return Path(self.save_dir) / self.filename

    def recompute_downloaded(self) -> int:
        self.downloaded = sum(seg.downloaded for seg in self.segments)
        return self.downloaded
