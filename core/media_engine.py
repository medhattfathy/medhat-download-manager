"""Streaming video/audio extractor engine powered by yt-dlp + ffmpeg."""

from __future__ import annotations

import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from .utils import sanitize_filename

STREAMING_HOST_RE = re.compile(
    r"(?:^|\.)("
    r"youtube\.com|youtu\.be|youtube-nocookie\.com|"
    r"vimeo\.com|dailymotion\.com|dai\.ly|"
    r"twitch\.tv|tiktok\.com|instagram\.com|"
    r"twitter\.com|x\.com|facebook\.com|fb\.watch|"
    r"soundcloud\.com|reddit\.com|v\.redd\.it|bilibili\.com"
    r")$",
    re.IGNORECASE,
)

STREAMING_MANIFEST_RE = re.compile(
    r"\.(m3u8|mpd|f4m)(?:$|\?|#)",
    re.IGNORECASE,
)

DIRECT_VIDEO_EXT_RE = re.compile(
    r"\.(mp4|m4v|webm|mkv|mov|flv|avi|wmv|ts|3gp)(?:$|\?|#)",
    re.IGNORECASE,
)

MEDIA_QUALITY_OPTIONS: dict[str, str] = {
    "Best Quality (MP4)": "best",
    "1080p Full HD (MP4)": "1080",
    "720p HD (MP4)": "720",
    "480p SD (MP4)": "480",
    "360p Low (MP4)": "360",
    "Audio Only (MP3)": "audio_mp3",
    "Audio Only (M4A)": "audio_m4a",
}

PRESET_TO_LABEL: dict[str, str] = {v: k for k, v in MEDIA_QUALITY_OPTIONS.items()}


class MediaPausedError(Exception):
    """Raised internally from yt-dlp progress hook when user pauses or stops a task."""


def is_streaming_manifest_url(url: str) -> bool:
    """Return True if URL points to an HLS/DASH/HDS manifest (m3u8/mpd/f4m)."""
    if not url:
        return False
    return bool(STREAMING_MANIFEST_RE.search(url.strip()))


def is_streaming_url(url: str) -> bool:
    """Return True if URL is a supported video/audio platform or streaming manifest."""
    if not url:
        return False
    if is_streaming_manifest_url(url):
        return True
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    host = (parsed.hostname or "").lower()
    if not STREAMING_HOST_RE.search(host):
        return False
    # Ignore bare YouTube homepage with no video path
    if host in {"youtube.com", "www.youtube.com"} and parsed.path in {"", "/"} and not parsed.query:
        return False
    return True


def find_ffmpeg() -> Optional[str]:
    """Locate ffmpeg executable (system PATH, PyInstaller bundle, or imageio-ffmpeg)."""
    found = shutil.which("ffmpeg")
    if found:
        return found

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass)
        bundled = mp / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
        if bundled.exists():
            return str(bundled)
        for match in mp.glob("ffmpeg*.exe" if sys.platform == "win32" else "ffmpeg*"):
            if match.is_file():
                return str(match)

    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return str(exe)
    except Exception:
        pass
    return None


def probe_media(
    url: str,
    timeout: float = 25.0,
    headers: Optional[dict[str, str]] = None,
) -> dict:
    """Extract metadata and available video heights for a streaming URL."""
    import yt_dlp  # type: ignore

    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": timeout,
        "nocheckcertificate": False,
    }
    if headers:
        opts["http_headers"] = dict(headers)
    ffmpeg_path = find_ffmpeg()
    if ffmpeg_path:
        opts["ffmpeg_location"] = ffmpeg_path

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise RuntimeError("Could not extract video information.")
            if info.get("entries"):
                info = next((e for e in info["entries"] if e), info)
    except Exception as exc:
        msg = str(exc)
        if "DRM" in msg.upper() or "WIDEVINE" in msg.upper() or "PLAYREADY" in msg.upper():
            raise RuntimeError("This video uses DRM protection and cannot be downloaded.") from exc
        raise

    title = str(info.get("title") or "video")
    uploader = str(info.get("uploader") or info.get("channel") or "")
    duration = int(info.get("duration") or 0)
    heights = sorted(
        {
            int(min(f["width"], f["height"]) if f.get("width") and f.get("height") else f["height"])
            for f in (info.get("formats") or [])
            if f.get("height") and f.get("vcodec") not in (None, "none")
        },
        reverse=True,
    )
    suggested_name = sanitize_filename(f"{title}.mp4")

    return {
        "is_media": True,
        "title": title,
        "filename": suggested_name,
        "uploader": uploader,
        "duration": duration,
        "heights": heights,
        "has_ffmpeg": bool(ffmpeg_path),
        "total_size": int(info.get("filesize") or info.get("filesize_approx") or -1),
        "supports_range": True,
        "content_type": "video/mp4",
    }


def format_duration(seconds: int) -> str:
    if seconds <= 0:
        return "—"
    mins, secs = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _build_format_options(
    preset: str, has_ffmpeg: bool
) -> tuple[str, list[dict], Optional[str], list[str]]:
    """Return (format_selector, postprocessors, merge_output_format, format_sort).

    Uses yt-dlp's `format_sort` with `res` first so higher resolutions (e.g. 1080p
    VP9/AV1 or vertical 1080x1920 Shorts/Reels/TikTok) are never downgraded to
    480p MP4 just because a lower resolution happens to be H.264/MP4.
    """
    postprocessors: list[dict] = []
    merge_format: Optional[str] = None

    if preset == "audio_mp3":
        if has_ffmpeg:
            return (
                "bestaudio/best",
                [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ],
                None,
                ["acodec:m4a", "abr", "asr"],
            )
        return ("bestaudio[ext=m4a]/bestaudio/best", [], None, ["abr", "asr"])

    if preset == "audio_m4a":
        return ("bestaudio[ext=m4a]/bestaudio/best", [], None, ["abr", "asr"])

    height_cap: Optional[int] = int(preset) if preset.isdigit() else None

    if height_cap:
        fmt_sort = [f"res:{height_cap}", "fps", "vcodec:h264", "acodec:m4a", "ext:mp4:m4a"]
    else:
        fmt_sort = ["res", "fps", "vcodec:h264", "acodec:m4a", "ext:mp4:m4a"]

    if has_ffmpeg:
        merge_format = "mp4"
        fmt = "bv*+ba/b"
    else:
        fmt = "b"

    return (fmt, postprocessors, merge_format, fmt_sort)


class _SilentLogger:
    def debug(self, msg: str) -> None:
        return

    def warning(self, msg: str) -> None:
        return

    def error(self, msg: str) -> None:
        return


def download_media(
    url: str,
    save_dir: str,
    preset: str,
    stop_event: threading.Event,
    custom_filename: str = "",
    ratelimit_bps: float = 0.0,
    headers: Optional[dict[str, str]] = None,
    on_progress: Optional[Callable[[dict], None]] = None,
    on_status: Optional[Callable[[str], None]] = None,
) -> Path:
    """Download video/audio stream with yt-dlp and return final output file path."""
    import yt_dlp  # type: ignore

    dest = Path(save_dir)
    dest.mkdir(parents=True, exist_ok=True)
    ffmpeg_path = find_ffmpeg()
    has_ffmpeg = bool(ffmpeg_path)
    fmt, postprocessors, merge_format, fmt_sort = _build_format_options(preset or "best", has_ffmpeg)

    if custom_filename:
        stem = sanitize_filename(Path(custom_filename).stem, fallback="video")
        outtmpl = str(dest / f"{stem}.%(ext)s")
    else:
        outtmpl = str(dest / "%(title).140B.%(ext)s")

    final_paths: list[str] = []
    last_emit = 0.0

    def progress_hook(d: dict) -> None:
        nonlocal last_emit
        if stop_event.is_set():
            raise MediaPausedError("Paused by user")

        status = d.get("status")
        if status == "downloading":
            now = time.monotonic()
            if now - last_emit < 0.12:
                return
            last_emit = now
            downloaded = int(d.get("downloaded_bytes") or 0)
            total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or -1)
            speed = float(d.get("speed") or 0.0)
            eta = d.get("eta")
            fname = d.get("filename") or ""
            if on_progress:
                on_progress(
                    {
                        "downloaded": downloaded,
                        "total": total,
                        "speed_bps": speed,
                        "eta": float(eta) if eta is not None else None,
                        "filename": Path(fname).name if fname else "",
                    }
                )
        elif status == "finished":
            fname = d.get("filename") or ""
            if fname:
                final_paths.append(fname)
            if on_status:
                on_status("merging")

    def postprocessor_hook(d: dict) -> None:
        if stop_event.is_set():
            raise MediaPausedError("Paused by user")
        if d.get("status") == "finished":
            fp = (d.get("info_dict") or {}).get("filepath")
            if fp:
                final_paths.append(str(fp))

    ydl_opts: dict = {
        "format": fmt,
        "format_sort": fmt_sort,
        "outtmpl": outtmpl,
        "noplaylist": True,
        "continuedl": True,
        "retries": 5,
        "fragment_retries": 5,
        "quiet": True,
        "no_warnings": True,
        "logger": _SilentLogger(),
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [postprocessor_hook],
        "windowsfilenames": True,
        "overwrites": False,
    }
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
    if merge_format:
        ydl_opts["merge_output_format"] = merge_format
    if postprocessors:
        ydl_opts["postprocessors"] = postprocessors
    if ratelimit_bps and ratelimit_bps > 0:
        ydl_opts["ratelimit"] = int(ratelimit_bps)
    if headers:
        ydl_opts["http_headers"] = dict(headers)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info:
                req = info.get("requested_downloads") or []
                for item in req:
                    if item.get("filepath"):
                        final_paths.append(str(item["filepath"]))
                try:
                    prepared = ydl.prepare_filename(info)
                    if prepared:
                        final_paths.append(prepared)
                except Exception:
                    pass
    except Exception as exc:
        msg = str(exc)
        if "DRM" in msg.upper() or "WIDEVINE" in msg.upper() or "PLAYREADY" in msg.upper():
            raise RuntimeError("This video uses DRM protection and cannot be downloaded.") from exc
        raise

    # Pick the newest existing output file matching recorded candidates
    existing = [Path(p) for p in reversed(final_paths) if p and Path(p).exists()]
    if existing:
        # Prefer mp4 / mp3 / m4a over intermediate streams
        for candidate in existing:
            if candidate.suffix.lower() in {".mp4", ".mp3", ".m4a", ".mkv", ".webm"}:
                return candidate
        return existing[0]

    # Fallback check for mp3/mp4 renamed by ffmpeg
    for p in reversed(final_paths):
        base = Path(p)
        for ext in (".mp3", ".mp4", ".m4a", ".mkv", ".webm"):
            alt = base.with_suffix(ext)
            if alt.exists():
                return alt

    raise RuntimeError("Download finished, but output file could not be located.")
