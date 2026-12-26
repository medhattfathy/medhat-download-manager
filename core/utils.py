"""Utility helpers for Medhat Download Manager."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse


INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def is_valid_url(url: str) -> bool:
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def sanitize_filename(name: str, fallback: str = "download.bin") -> str:
    if not name:
        return fallback
    name = unquote(name).strip().strip(".")
    name = INVALID_WIN_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        return fallback
    stem = Path(name).stem.upper()
    if stem in RESERVED_NAMES:
        name = f"_{name}"
    if len(name) > 200:
        ext = Path(name).suffix[:20]
        name = name[: 200 - len(ext)] + ext
    return name


def parse_content_disposition_filename(header_val: Optional[str]) -> Optional[str]:
    if not header_val:
        return None
    # RFC 5987 filename*=UTF-8''...
    match_ext = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;]+)", header_val)
    if match_ext:
        return sanitize_filename(match_ext.group(1).strip().strip('"'))
    match_std = re.search(r'filename\s*=\s*"([^"]+)"', header_val)
    if match_std:
        return sanitize_filename(match_std.group(1))
    match_bare = re.search(r"filename\s*=\s*([^;\s]+)", header_val)
    if match_bare:
        return sanitize_filename(match_bare.group(1).strip('"'))
    return None


def guess_filename_from_url(url: str, fallback: str = "download.bin") -> str:
    parsed = urlparse(url)
    path_name = os.path.basename(unquote(parsed.path))
    if path_name:
        return sanitize_filename(path_name, fallback=fallback)
    return fallback


def ensure_unique_filepath(directory: str, filename: str) -> str:
    """Return a filename that does not collide with an existing file in directory."""
    base_dir = Path(directory)
    base_dir.mkdir(parents=True, exist_ok=True)
    candidate = base_dir / filename
    if not candidate.exists():
        return filename
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        new_name = f"{stem} ({counter}){suffix}"
        if not (base_dir / new_name).exists():
            return new_name
        counter += 1


def format_bytes(size: Optional[float]) -> str:
    if size is None or size < 0:
        return "Unknown"
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(size)
    for unit in units:
        if val < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(val)} B"
            return f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} TB"


def format_speed(bps: float) -> str:
    if bps <= 0:
        return "0 B/s"
    return f"{format_bytes(bps)}/s"


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0 or seconds > 99 * 3600 * 24:
        return "—"
    total = int(round(seconds))
    if total < 60:
        return f"{total}s"
    mins, secs = divmod(total, 60)
    if mins < 60:
        return f"{mins}m {secs:02d}s"
    hours, mins = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h {mins:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours:02d}h"


def compute_sha256(filepath: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def open_file(path: Path) -> None:
    if not path.exists():
        return
    if sys.platform == "win32":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def reveal_in_folder(path: Path) -> None:
    if sys.platform == "win32":
        if path.exists():
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif path.parent.exists():
            os.startfile(str(path.parent))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        target = path.parent if path.exists() else path
        subprocess.Popen(["xdg-open", str(target)])
