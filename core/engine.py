"""Multi-connection segmented download engine for Medhat Download Manager."""

from __future__ import annotations

import ctypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Dict, List, Optional

import requests

from .media_engine import MediaPausedError, download_media, is_streaming_url, probe_media
from .models import DownloadStatus, DownloadTask, SegmentState, detect_category
from .storage import Storage
from .utils import (
    compute_sha256,
    ensure_unique_filepath,
    guess_filename_from_url,
    is_valid_url,
    parse_content_disposition_filename,
    sanitize_filename,
)

CHUNK_SIZE = 64 * 1024  # 64 KB socket read chunk
MIN_SPLIT_SIZE = 256 * 1024  # 256 KB minimum per half when splitting dynamically
MAX_RETRIES = 5
AUTO_SHA256_LIMIT = 256 * 1024 * 1024  # 256 MB
PARTS_DIR_NAME = ".medhat_dm_parts"

NON_MEDIA_EXTENSIONS = (
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".cab",
    ".exe", ".msi", ".msix", ".appx", ".apk", ".dmg", ".pkg", ".deb", ".rpm",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv",
    ".rtf", ".epub", ".bin", ".img", ".rom", ".torrent", ".srt", ".sub",
    ".json", ".xml", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".psd",
    ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus",
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm",
)


def _looks_like_file_download(filename: str, url: str) -> bool:
    name_l = (filename or "").lower()
    if name_l.endswith(NON_MEDIA_EXTENSIONS):
        return True
    url_l = (url or "").lower()
    if "attachment.php" in url_l or "content-disposition=attachment" in url_l:
        return True
    return False


class TokenBucket:
    """Thread-safe token bucket bandwidth limiter (bytes per second)."""

    def __init__(self, rate_bps: float = 0.0) -> None:
        self._lock = threading.Lock()
        self._rate = max(0.0, float(rate_bps))
        self._tokens = max(float(CHUNK_SIZE), self._rate) if self._rate > 0 else 0.0
        self._last = time.monotonic()

    @property
    def rate(self) -> float:
        with self._lock:
            return self._rate

    def set_rate(self, rate_bps: float) -> None:
        with self._lock:
            self._rate = max(0.0, float(rate_bps))
            if self._rate > 0:
                self._tokens = min(self._tokens, max(float(CHUNK_SIZE), self._rate * 0.25))
            self._last = time.monotonic()

    def consume(self, amount: int, stop_event: threading.Event) -> bool:
        """Consume tokens for `amount` bytes. Returns False if stopped early."""
        remaining = float(amount)
        while remaining > 0:
            if stop_event.is_set():
                return False
            with self._lock:
                rate = self._rate
                if rate <= 0:
                    return True
                now = time.monotonic()
                elapsed = max(0.0, now - self._last)
                self._last = now
                burst = max(float(CHUNK_SIZE), rate * 0.25)
                self._tokens = min(burst, self._tokens + elapsed * rate)
                if self._tokens >= remaining:
                    self._tokens -= remaining
                    return True
                if self._tokens > 0:
                    remaining -= self._tokens
                    self._tokens = 0.0
                wait_time = min(0.1, remaining / rate)
            stop_event.wait(wait_time)
        return not stop_event.is_set()


def _hide_dir_windows(path: Path) -> None:
    if sys.platform == "win32" and path.exists():
        try:
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)  # FILE_ATTRIBUTE_HIDDEN
        except Exception:
            pass


def _parse_content_range_total(header_val: Optional[str]) -> Optional[int]:
    if not header_val:
        return None
    # e.g. "bytes 0-0/123456" or "bytes 0-100/*"
    m = re.match(r"bytes\s+\d+-\d+/(\d+)", header_val.strip(), re.IGNORECASE)
    if m:
        return int(m.group(1))
    m_star = re.match(r"bytes\s+\*/(\d+)", header_val.strip(), re.IGNORECASE)
    if m_star:
        return int(m_star.group(1))
    return None


def probe_url(
    url: str,
    headers: Optional[dict[str, str]] = None,
    user_agent: str = "MedhatDownloadManager/1.0",
    timeout: float = 20.0,
) -> dict:
    """Inspect a URL to discover final URL, size, range support, filename, and validators."""
    req_headers = {"User-Agent": user_agent, "Accept-Encoding": "identity"}
    if headers:
        req_headers.update(headers)

    session = requests.Session()
    final_url = url
    total_size = -1
    supports_range = False
    content_type = ""
    etag = ""
    last_modified = ""
    filename: Optional[str] = None

    try:
        try:
            resp = session.head(url, headers=req_headers, allow_redirects=True, timeout=timeout)
            if resp.status_code < 400:
                final_url = resp.url or url
                content_type = resp.headers.get("Content-Type", "")
                etag = resp.headers.get("ETag", "")
                last_modified = resp.headers.get("Last-Modified", "")
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total_size = int(cl)
                ar = resp.headers.get("Accept-Ranges", "")
                if "bytes" in ar.lower():
                    supports_range = True
                filename = parse_content_disposition_filename(
                    resp.headers.get("Content-Disposition")
                )
        except requests.RequestException:
            pass

        # Verify range support (and fetch missing headers) using GET Range: bytes=0-0
        if not supports_range or total_size <= 0 or not filename:
            probe_headers = dict(req_headers)
            probe_headers["Range"] = "bytes=0-0"
            with session.get(
                final_url,
                headers=probe_headers,
                allow_redirects=True,
                stream=True,
                timeout=timeout,
            ) as resp:
                resp.raise_for_status()
                final_url = resp.url or final_url
                content_type = resp.headers.get("Content-Type", content_type)
                etag = resp.headers.get("ETag", etag)
                last_modified = resp.headers.get("Last-Modified", last_modified)
                if not filename:
                    filename = parse_content_disposition_filename(
                        resp.headers.get("Content-Disposition")
                    )
                if resp.status_code == 206:
                    supports_range = True
                    cr_total = _parse_content_range_total(resp.headers.get("Content-Range"))
                    if cr_total is not None and cr_total >= 0:
                        total_size = cr_total
                elif resp.status_code == 200:
                    supports_range = False
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        total_size = int(cl)
    finally:
        session.close()

    if not filename:
        filename = guess_filename_from_url(final_url)

    return {
        "final_url": final_url,
        "total_size": total_size,
        "supports_range": supports_range,
        "filename": sanitize_filename(filename),
        "content_type": content_type,
        "etag": etag,
        "last_modified": last_modified,
    }


class _ActiveDownload:
    """Runtime execution state for one active DownloadTask."""

    def __init__(self, task: DownloadTask, manager: "DownloadManager") -> None:
        self.task = task
        self.manager = manager
        self.stop_event = threading.Event()
        self.seg_lock = threading.RLock()
        self.task_limiter = TokenBucket(task.speed_limit_bps)
        self.parts_dir = Path(task.save_dir) / PARTS_DIR_NAME / task.id
        self.thread: Optional[threading.Thread] = None
        self.speed_samples: deque[tuple[float, int]] = deque(maxlen=60)
        self._bytes_since_save = 0
        self._last_save_time = time.monotonic()
        self._last_ui_time = 0.0
        self._next_seg_index = 0
        self._error: Optional[str] = None
        self._worker_errors: List[str] = []

    def _part_path(self, seg_index: int) -> Path:
        return self.parts_dir / f"part_{seg_index:04d}.tmp"

    def _init_segments(self) -> None:
        task = self.task
        self.parts_dir.mkdir(parents=True, exist_ok=True)
        _hide_dir_windows(self.parts_dir.parent)

        if task.supports_range and task.total_size > 0:
            # Choose sensible segment count based on file size
            conn = max(1, min(16, int(task.connections)))
            if task.total_size < MIN_SPLIT_SIZE:
                conn = 1
            else:
                max_by_size = max(1, task.total_size // MIN_SPLIT_SIZE)
                conn = min(conn, max_by_size)

            part_size = task.total_size // conn
            segments: List[SegmentState] = []
            start = 0
            for i in range(conn):
                end = task.total_size - 1 if i == conn - 1 else start + part_size - 1
                segments.append(SegmentState(index=i, start=start, end=end))
                start = end + 1
            task.segments = segments
        else:
            task.segments = [SegmentState(index=0, start=0, end=max(-1, task.total_size - 1) if task.total_size > 0 else -1)]

        self._next_seg_index = len(task.segments)
        task.recompute_downloaded()

    def _sync_segments_with_disk(self) -> None:
        """Ensure persisted segment byte counts never exceed bytes actually flushed on disk."""
        with self.seg_lock:
            for seg in self.task.segments:
                p = self._part_path(seg.index)
                if not p.exists():
                    seg.downloaded = 0
                    seg.done = False
                else:
                    disk_size = p.stat().st_size
                    if seg.total >= 0:
                        if disk_size > seg.total:
                            with open(p, "r+b") as f:
                                f.truncate(seg.total)
                            disk_size = seg.total
                        seg.downloaded = disk_size
                        seg.done = disk_size >= seg.total
                    else:
                        seg.downloaded = disk_size
                        # Non-range streams must restart from 0 unless already completed
                        if not seg.done:
                            seg.downloaded = 0
                            try:
                                p.unlink()
                            except OSError:
                                pass
                seg.speed_bps = 0.0
            self._next_seg_index = max((s.index for s in self.task.segments), default=-1) + 1
            self.task.recompute_downloaded()

    def _claim_or_split_segment(self) -> Optional[SegmentState]:
        """Find an unclaimed incomplete segment, or dynamically split the largest active one."""
        with self.seg_lock:
            for seg in self.task.segments:
                if not seg.done and seg.index not in self._in_flight:
                    self._in_flight.add(seg.index)
                    return seg

            if not self.task.supports_range or self.task.total_size <= 0:
                return None

            # Dynamic work-stealing: split the segment with the largest remaining bytes
            best_seg: Optional[SegmentState] = None
            best_remaining = 0
            for seg in self.task.segments:
                if seg.done or seg.end < 0:
                    continue
                rem = seg.end - seg.current_pos + 1
                if rem > best_remaining:
                    best_remaining = rem
                    best_seg = seg

            if best_seg is not None and best_remaining >= 2 * MIN_SPLIT_SIZE:
                split_point = best_seg.current_pos + (best_remaining // 2)
                new_seg = SegmentState(
                    index=self._next_seg_index,
                    start=split_point,
                    end=best_seg.end,
                    downloaded=0,
                    done=False,
                )
                self._next_seg_index += 1
                best_seg.end = split_point - 1
                self.task.segments.append(new_seg)
                self._in_flight.add(new_seg.index)
                return new_seg
            return None

    def _record_progress(self, num_bytes: int, force_notify: bool = False) -> None:
        now = time.monotonic()
        with self.seg_lock:
            self.task.recompute_downloaded()
            if num_bytes > 0:
                self.speed_samples.append((now, num_bytes))
                self._bytes_since_save += num_bytes

            # Keep last 2.5 seconds for smooth speed average
            cutoff = now - 2.5
            while self.speed_samples and self.speed_samples[0][0] < cutoff:
                self.speed_samples.popleft()

            if self.speed_samples:
                span = max(0.25, now - self.speed_samples[0][0])
                total_recent = sum(b for _, b in self.speed_samples)
                speed = total_recent / span
            else:
                speed = 0.0
            self.task.speed_bps = speed

            if self.task.total_size > 0 and speed > 0:
                rem = max(0, self.task.total_size - self.task.downloaded)
                self.task.eta_seconds = rem / speed
            else:
                self.task.eta_seconds = None

            should_save = force_notify or (
                self._bytes_since_save >= 512 * 1024 and (now - self._last_save_time) >= 0.75
            )
            should_notify = force_notify or (now - self._last_ui_time) >= 0.12

            if should_save:
                self._bytes_since_save = 0
                self._last_save_time = now
            if should_notify:
                self._last_ui_time = now

        if should_save:
            self.manager.storage.save_task(self.task)
        if should_notify:
            self.manager._emit_update(self.task)

    def _worker_loop(self, worker_id: int) -> None:
        session = requests.Session()
        ua = self.manager.get_user_agent()
        try:
            while not self.stop_event.is_set():
                seg = self._claim_or_split_segment()
                if seg is None:
                    return
                try:
                    self._download_segment(session, seg, ua)
                except Exception as exc:
                    if not self.stop_event.is_set():
                        with self.seg_lock:
                            self._worker_errors.append(str(exc))
                        self.stop_event.set()
                        return
                finally:
                    with self.seg_lock:
                        self._in_flight.discard(seg.index)
        finally:
            session.close()

    def _download_segment(self, session: requests.Session, seg: SegmentState, user_agent: str) -> None:
        part_path = self._part_path(seg.index)
        part_path.parent.mkdir(parents=True, exist_ok=True)
        target_url = self.task.final_url or self.task.url

        attempt = 0
        while not self.stop_event.is_set():
            with self.seg_lock:
                if seg.end >= 0 and seg.downloaded >= (seg.end - seg.start + 1):
                    seg.done = True
                    seg.speed_bps = 0.0
                    return
                start_byte = seg.start + seg.downloaded
                end_byte = seg.end

            req_headers = {"User-Agent": user_agent, "Accept-Encoding": "identity"}
            if self.task.headers:
                req_headers.update(self.task.headers)

            use_range = self.task.supports_range and end_byte >= 0
            if use_range:
                req_headers["Range"] = f"bytes={start_byte}-{end_byte}"
                if self.task.etag:
                    req_headers["If-Range"] = self.task.etag
                elif self.task.last_modified:
                    req_headers["If-Range"] = self.task.last_modified

            mode = "ab" if (use_range and seg.downloaded > 0 and part_path.exists()) else "wb"
            if mode == "wb" and seg.downloaded > 0 and not use_range:
                with self.seg_lock:
                    seg.downloaded = 0

            last_seg_t = time.monotonic()
            last_seg_bytes = 0

            try:
                with session.get(
                    target_url,
                    headers=req_headers,
                    stream=True,
                    allow_redirects=True,
                    timeout=(15, 30),
                ) as resp:
                    if resp.status_code == 416:
                        # Range not satisfiable — verify if segment already complete
                        with self.seg_lock:
                            if seg.end >= 0 and seg.downloaded >= (seg.end - seg.start + 1):
                                seg.done = True
                                return
                        raise RuntimeError(f"HTTP 416 for segment {seg.index}")

                    resp.raise_for_status()

                    if use_range and start_byte > 0 and resp.status_code == 200:
                        # Server ignored Range header (file changed or range disabled)
                        if seg.index == 0 and start_byte == 0:
                            mode = "wb"
                        else:
                            raise RuntimeError(
                                "Server stopped supporting range requests or file changed."
                            )

                    attempt = 0  # Reset retries after successful HTTP response
                    with open(part_path, mode) as f:
                        for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                            if self.stop_event.is_set():
                                f.flush()
                                return
                            if not chunk:
                                continue

                            # Throttle (task-level then global)
                            if not self.task_limiter.consume(len(chunk), self.stop_event):
                                f.flush()
                                return
                            if not self.manager.global_limiter.consume(len(chunk), self.stop_event):
                                f.flush()
                                return

                            with self.seg_lock:
                                if seg.end >= 0:
                                    allowed = (seg.end - seg.start + 1) - seg.downloaded
                                    if allowed <= 0:
                                        seg.done = True
                                        seg.speed_bps = 0.0
                                        f.flush()
                                        return
                                    if len(chunk) > allowed:
                                        chunk = chunk[:allowed]

                            f.write(chunk)
                            n = len(chunk)

                            with self.seg_lock:
                                seg.downloaded += n
                                now_s = time.monotonic()
                                last_seg_bytes += n
                                dt = now_s - last_seg_t
                                if dt >= 0.4:
                                    seg.speed_bps = last_seg_bytes / dt
                                    last_seg_t = now_s
                                    last_seg_bytes = 0
                                completed_seg = (
                                    seg.end >= 0 and seg.downloaded >= (seg.end - seg.start + 1)
                                )
                                if completed_seg:
                                    seg.done = True
                                    seg.speed_bps = 0.0

                            self._record_progress(n)

                            if completed_seg:
                                f.flush()
                                return
                        f.flush()

                # Stream EOF reached
                with self.seg_lock:
                    if seg.end < 0:
                        seg.done = True
                        seg.speed_bps = 0.0
                        return
                    if seg.downloaded >= (seg.end - seg.start + 1):
                        seg.done = True
                        seg.speed_bps = 0.0
                        return
                    raise RuntimeError(
                        f"Incomplete segment {seg.index}: got {seg.downloaded}/{seg.end - seg.start + 1}"
                    )

            except Exception as exc:
                if self.stop_event.is_set():
                    return
                attempt += 1
                if attempt > MAX_RETRIES:
                    raise RuntimeError(f"Failed after {MAX_RETRIES} retries: {exc}") from exc
                backoff = min(10.0, 1.5 ** (attempt - 1))
                self.stop_event.wait(backoff)

    def _merge_segments(self) -> None:
        self.task.status = DownloadStatus.MERGING
        self.task.speed_bps = 0.0
        self.task.eta_seconds = 0.0
        self.manager._emit_update(self.task)

        ordered = sorted(self.task.segments, key=lambda s: s.start)
        dest_dir = Path(self.task.save_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        final_path = self.task.output_path
        tmp_merged = dest_dir / f".{self.task.filename}.{self.task.id}.merging"

        try:
            total_written = 0
            with open(tmp_merged, "wb") as out_f:
                for seg in ordered:
                    p = self._part_path(seg.index)
                    if not p.exists():
                        raise RuntimeError(f"Missing segment file: {p.name}")
                    with open(p, "rb") as in_f:
                        if seg.total >= 0:
                            remaining = seg.total
                            while remaining > 0:
                                data = in_f.read(min(1024 * 1024, remaining))
                                if not data:
                                    raise RuntimeError(f"Segment {seg.index} truncated during merge")
                                out_f.write(data)
                                remaining -= len(data)
                                total_written += len(data)
                        else:
                            while True:
                                data = in_f.read(1024 * 1024)
                                if not data:
                                    break
                                out_f.write(data)
                                total_written += len(data)

            if self.task.total_size > 0 and total_written != self.task.total_size:
                raise RuntimeError(
                    f"Size mismatch after merge: got {total_written}, expected {self.task.total_size}"
                )

            if final_path.exists():
                unique_name = ensure_unique_filepath(self.task.save_dir, self.task.filename)
                self.task.filename = unique_name
                final_path = self.task.output_path

            os.replace(str(tmp_merged), str(final_path))
            self.task.total_size = total_written
            self.task.downloaded = total_written

            # Compute SHA-256 automatically for reasonably sized files
            if total_written <= AUTO_SHA256_LIMIT:
                self.task.sha256 = compute_sha256(final_path)

            # Cleanup segment temp directory
            shutil.rmtree(self.parts_dir, ignore_errors=True)
            parent_parts = self.parts_dir.parent
            if parent_parts.exists():
                try:
                    if not any(parent_parts.iterdir()):
                        parent_parts.rmdir()
                except OSError:
                    pass
        except Exception:
            if tmp_merged.exists():
                try:
                    tmp_merged.unlink()
                except OSError:
                    pass
            raise

    def _run_media(self) -> None:
        task = self.task
        try:
            task.status = DownloadStatus.PROBING
            task.error_msg = ""
            self.manager._emit_update(task)

            if not task.filename:
                try:
                    info = probe_media(task.url, headers=task.headers or None)
                    if info.get("filename"):
                        task.filename = info["filename"]
                        task.category = "Music" if task.media_format.startswith("audio") else "Video"
                    if info.get("total_size", -1) > 0:
                        task.total_size = info["total_size"]
                    task.supports_range = True
                except Exception:
                    pass

            if self.stop_event.is_set():
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                self.manager.storage.save_task(task)
                self.manager._emit_update(task)
                return

            task.status = DownloadStatus.DOWNLOADING
            task.category = "Music" if task.media_format.startswith("audio") else "Video"
            self.manager.storage.save_task(task)
            self.manager._emit_update(task)

            # Determine effective speed limit (min of non-zero task/global limits)
            limits = [
                lim
                for lim in (float(task.speed_limit_bps), self.manager.global_limiter.rate)
                if lim > 0
            ]
            ratelimit_bps = min(limits) if limits else 0.0

            def on_progress(p: dict) -> None:
                task.downloaded = int(p.get("downloaded", task.downloaded))
                if int(p.get("total", -1)) > 0:
                    task.total_size = int(p["total"])
                task.speed_bps = float(p.get("speed_bps", 0.0))
                task.eta_seconds = p.get("eta")
                fname = p.get("filename")
                if fname and not task.filename:
                    task.filename = fname
                self.manager._emit_update(task)

            def on_status(st: str) -> None:
                if st == "merging":
                    task.status = DownloadStatus.MERGING
                    task.speed_bps = 0.0
                    self.manager._emit_update(task)

            final_path = download_media(
                url=task.url,
                save_dir=task.save_dir,
                preset=task.media_format or "best",
                stop_event=self.stop_event,
                custom_filename=task.filename if task.filename and not task.filename.endswith(".part") else "",
                ratelimit_bps=ratelimit_bps,
                headers=task.headers or None,
                on_progress=on_progress,
                on_status=on_status,
            )

            task.save_dir = str(final_path.parent)
            task.filename = final_path.name
            task.category = detect_category(task.filename)
            file_size = final_path.stat().st_size if final_path.exists() else task.downloaded
            task.total_size = file_size
            task.downloaded = file_size
            if file_size <= AUTO_SHA256_LIMIT and final_path.exists():
                task.sha256 = compute_sha256(final_path)
            task.status = DownloadStatus.COMPLETED
            task.completed_at = time.time()
            task.speed_bps = 0.0
            task.eta_seconds = 0.0
            task.error_msg = ""
            task.headers.pop("Cookie", None)
            self.manager.storage.save_task(task)
            self.manager._emit_update(task)
            self.manager._on_task_completed(task)
        except MediaPausedError:
            task.status = DownloadStatus.PAUSED
            task.speed_bps = 0.0
            task.eta_seconds = None
            self.manager.storage.save_task(task)
            self.manager._emit_update(task)
        except Exception as exc:
            if self.stop_event.is_set():
                task.status = DownloadStatus.PAUSED
            else:
                task.status = DownloadStatus.ERROR
                task.error_msg = str(exc)
            task.speed_bps = 0.0
            task.eta_seconds = None
            self.manager.storage.save_task(task)
            self.manager._emit_update(task)
        finally:
            self.manager._finalize_active(task.id)

    def run(self) -> None:
        task = self.task
        if task.is_media:
            self._run_media()
            return
        self._in_flight: set[int] = set()
        try:
            # Probe URL if first run or metadata missing
            needs_probe = not task.segments or (not task.final_url)
            if needs_probe:
                task.status = DownloadStatus.PROBING
                task.error_msg = ""
                self.manager._emit_update(task)
                try:
                    info = probe_url(
                        task.url,
                        headers=task.headers,
                        user_agent=self.manager.get_user_agent(),
                    )
                except requests.HTTPError as http_exc:
                    code = getattr(getattr(http_exc, "response", None), "status_code", None)
                    # Only fall back to yt-dlp for webpage/streaming URLs, NEVER for file downloads (.rar/.zip/.exe/attachment.php)
                    if code in {400, 403, 405, 406, 429} and not _looks_like_file_download(
                        task.filename, task.url
                    ):
                        task.is_media = True
                        task.segments = []
                        self.manager.storage.save_task(task)
                        self._run_media()
                        return
                    raise
                task.final_url = info["final_url"]
                task.total_size = info["total_size"]
                task.supports_range = info["supports_range"]
                task.content_type = info["content_type"]
                task.etag = info["etag"]
                task.last_modified = info["last_modified"]

                # Auto-switch HTML webpages (e.g. arbitrary video pages) to yt-dlp extractor
                ctype_lower = (task.content_type or "").lower()
                is_explicit_html = task.filename.lower().endswith((".html", ".htm"))
                if (
                    ("text/html" in ctype_lower or "application/xhtml" in ctype_lower)
                    and not is_explicit_html
                ):
                    if _looks_like_file_download(task.filename, task.url):
                        label = task.filename or "requested file"
                        raise RuntimeError(
                            f"Server returned a webpage (HTML) instead of '{label}'. "
                            "Make sure you are logged in and reload the browser extension (v1.4.0) so session cookies are sent."
                        )
                    task.is_media = True
                    task.segments = []
                    self.manager.storage.save_task(task)
                    self._run_media()
                    return

                if not task.filename:
                    task.filename = ensure_unique_filepath(task.save_dir, info["filename"])
                task.category = detect_category(task.filename)
                self._init_segments()
                self.manager.storage.save_task(task)
            else:
                # Resuming: validate server file did not change if validators exist
                if task.etag or task.last_modified:
                    try:
                        info = probe_url(
                            task.url,
                            headers=task.headers,
                            user_agent=self.manager.get_user_agent(),
                        )
                        changed = False
                        if task.etag and info["etag"] and info["etag"] != task.etag:
                            changed = True
                        elif (
                            task.last_modified
                            and info["last_modified"]
                            and info["last_modified"] != task.last_modified
                            and info["total_size"] != task.total_size
                        ):
                            changed = True
                        if changed:
                            task.final_url = info["final_url"]
                            task.total_size = info["total_size"]
                            task.supports_range = info["supports_range"]
                            task.etag = info["etag"]
                            task.last_modified = info["last_modified"]
                            shutil.rmtree(self.parts_dir, ignore_errors=True)
                            self._init_segments()
                        else:
                            # Refresh final URL in case a temporary CDN link redirected
                            task.final_url = info["final_url"]
                            self._sync_segments_with_disk()
                    except Exception:
                        # Fall back to resuming with cached metadata
                        self._sync_segments_with_disk()
                else:
                    self._sync_segments_with_disk()

            if self.stop_event.is_set():
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                self.manager.storage.save_task(task)
                self.manager._emit_update(task)
                return

            task.status = DownloadStatus.DOWNLOADING
            task.error_msg = ""
            self.manager.storage.save_task(task)
            self.manager._emit_update(task)

            # Determine worker count
            if task.supports_range and task.total_size > 0:
                num_workers = max(1, min(16, int(task.connections)))
                if task.total_size < MIN_SPLIT_SIZE:
                    num_workers = 1
            else:
                num_workers = 1

            workers = [
                threading.Thread(target=self._worker_loop, args=(i,), daemon=True)
                for i in range(num_workers)
            ]
            for w in workers:
                w.start()
            for w in workers:
                w.join()

            if self._worker_errors:
                task.status = DownloadStatus.ERROR
                task.error_msg = self._worker_errors[0]
                task.speed_bps = 0.0
                task.eta_seconds = None
                self.manager.storage.save_task(task)
                self.manager._emit_update(task)
                return

            if self.stop_event.is_set():
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                task.eta_seconds = None
                for seg in task.segments:
                    seg.speed_bps = 0.0
                task.recompute_downloaded()
                self.manager.storage.save_task(task)
                self.manager._emit_update(task)
                return

            # Merge completed segments
            self._merge_segments()
            task.status = DownloadStatus.COMPLETED
            task.completed_at = time.time()
            task.speed_bps = 0.0
            task.eta_seconds = 0.0
            task.error_msg = ""
            task.headers.pop("Cookie", None)
            self.manager.storage.save_task(task)
            self.manager._emit_update(task)
            self.manager._on_task_completed(task)

        except Exception as exc:
            task.status = DownloadStatus.ERROR
            task.error_msg = str(exc)
            task.speed_bps = 0.0
            task.eta_seconds = None
            self.manager.storage.save_task(task)
            self.manager._emit_update(task)
        finally:
            self.manager._finalize_active(task.id)


class DownloadManager:
    """High-level coordinator managing queue, concurrency, speed limits, and callbacks."""

    def __init__(self, storage: Optional[Storage] = None) -> None:
        self.storage = storage or Storage()
        self._lock = threading.RLock()
        self._tasks: Dict[str, DownloadTask] = {}
        self._active: Dict[str, _ActiveDownload] = {}
        self._listeners: List[Callable[[DownloadTask], None]] = []
        self._completion_listeners: List[Callable[[DownloadTask], None]] = []
        self._shutdown_event = threading.Event()

        settings = self.storage.get_all_settings()
        if not settings.get("browser_api_token"):
            token = secrets.token_urlsafe(24)
            self.storage.set_setting("browser_api_token", token)

        limit_kbps = float(settings.get("speed_limit_kbps", 0) or 0)
        self.global_limiter = TokenBucket(limit_kbps * 1024.0)

        for task in self.storage.load_all_tasks():
            self._tasks[task.id] = task

        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
        self._scheduler_thread.start()

    def add_listener(self, callback: Callable[[DownloadTask], None]) -> None:
        with self._lock:
            self._listeners.append(callback)

    def add_completion_listener(self, callback: Callable[[DownloadTask], None]) -> None:
        with self._lock:
            self._completion_listeners.append(callback)

    def _emit_update(self, task: DownloadTask) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(task)
            except Exception:
                pass

    def _on_task_completed(self, task: DownloadTask) -> None:
        with self._lock:
            listeners = list(self._completion_listeners)
        for cb in listeners:
            try:
                cb(task)
            except Exception:
                pass

    def get_user_agent(self) -> str:
        return str(self.storage.get_setting("user_agent", "MedhatDownloadManager/1.0"))

    def set_global_speed_limit_kbps(self, kbps: float) -> None:
        kbps = max(0.0, float(kbps))
        self.storage.set_setting("speed_limit_kbps", kbps)
        self.global_limiter.set_rate(kbps * 1024.0)

    def set_max_concurrent(self, count: int) -> None:
        self.storage.set_setting("max_concurrent", max(1, min(10, int(count))))

    def list_tasks(self) -> List[DownloadTask]:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda t: t.created_at, reverse=True)

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        with self._lock:
            return self._tasks.get(task_id)

    def total_speed_bps(self) -> float:
        with self._lock:
            return sum(
                t.speed_bps
                for t in self._tasks.values()
                if t.status == DownloadStatus.DOWNLOADING
            )

    def add_download(
        self,
        url: str,
        save_dir: Optional[str] = None,
        filename: Optional[str] = None,
        connections: Optional[int] = None,
        speed_limit_kbps: float = 0.0,
        start_now: bool = True,
        headers: Optional[dict[str, str]] = None,
        is_media: Optional[bool] = None,
        media_format: str = "best",
    ) -> DownloadTask:
        url = url.strip()
        if not is_valid_url(url):
            raise ValueError("Invalid URL. Only http:// and https:// URLs are supported.")

        media_mode = is_streaming_url(url) if is_media is None else bool(is_media)
        settings = self.storage.get_all_settings()
        target_dir = save_dir or str(settings["default_save_dir"])
        Path(target_dir).mkdir(parents=True, exist_ok=True)
        conn = int(connections if connections is not None else settings["default_connections"])
        conn = max(1, min(16, conn))

        clean_name = ""
        if filename:
            clean_name = sanitize_filename(filename) if media_mode else ensure_unique_filepath(target_dir, sanitize_filename(filename))

        category = (
            ("Music" if media_format.startswith("audio") else "Video")
            if media_mode
            else detect_category(clean_name or guess_filename_from_url(url))
        )

        task = DownloadTask(
            url=url,
            save_dir=target_dir,
            filename=clean_name,
            connections=conn,
            speed_limit_bps=int(max(0.0, speed_limit_kbps) * 1024.0),
            status=DownloadStatus.QUEUED if start_now else DownloadStatus.PAUSED,
            category=category,
            headers=dict(headers) if headers else {},
            is_media=media_mode,
            media_format=media_format or "best",
        )

        with self._lock:
            self._tasks[task.id] = task
        self.storage.save_task(task)
        self._emit_update(task)
        if start_now:
            self._schedule_now()
        return task

    def resume_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.status == DownloadStatus.COMPLETED:
                return
            if task_id in self._active:
                return
            # Recover any file attachment previously misrouted to yt-dlp
            if task.is_media and _looks_like_file_download(task.filename, task.url) and not is_streaming_url(task.url):
                task.is_media = False
            task.status = DownloadStatus.QUEUED
            task.error_msg = ""
        self.storage.save_task(task)
        self._emit_update(task)
        self._schedule_now()

    def pause_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            active = self._active.get(task_id)
            if active:
                active.stop_event.set()
            elif task.status in {DownloadStatus.QUEUED, DownloadStatus.ERROR}:
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                self.storage.save_task(task)
                self._emit_update(task)

    def restart_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            active = self._active.get(task_id)
            if active:
                active.stop_event.set()
        if active and active.thread:
            active.thread.join(timeout=5.0)
        parts_dir = Path(task.save_dir) / PARTS_DIR_NAME / task.id
        shutil.rmtree(parts_dir, ignore_errors=True)
        with self._lock:
            if task.is_media and _looks_like_file_download(task.filename, task.url) and not is_streaming_url(task.url):
                task.is_media = False
            task.segments = []
            task.downloaded = 0
            task.speed_bps = 0.0
            task.eta_seconds = None
            task.sha256 = ""
            task.error_msg = ""
            task.completed_at = None
            task.status = DownloadStatus.QUEUED
        self.storage.save_task(task)
        self._emit_update(task)
        self._schedule_now()

    def pause_all(self) -> None:
        for t in self.list_tasks():
            if t.status in {DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED, DownloadStatus.PROBING}:
                self.pause_task(t.id)

    def resume_all(self) -> None:
        for t in self.list_tasks():
            if t.status in {DownloadStatus.PAUSED, DownloadStatus.ERROR}:
                self.resume_task(t.id)

    def clear_completed(self) -> int:
        """Remove all completed downloads from the list (keeps files on disk)."""
        completed_ids = [
            t.id for t in self.list_tasks() if t.status == DownloadStatus.COMPLETED
        ]
        for tid in completed_ids:
            self.remove_task(tid, delete_file=False)
        return len(completed_ids)

    def remove_task(self, task_id: str, delete_file: bool = False) -> None:
        with self._lock:
            task = self._tasks.pop(task_id, None)
            active = self._active.get(task_id)
            if active:
                active.stop_event.set()
        if active and active.thread:
            active.thread.join(timeout=3.0)
        if task:
            parts_dir = Path(task.save_dir) / PARTS_DIR_NAME / task.id
            shutil.rmtree(parts_dir, ignore_errors=True)
            if delete_file and task.filename:
                fp = task.output_path
                if fp.exists():
                    try:
                        fp.unlink()
                    except OSError:
                        pass
        self.storage.delete_task(task_id)

    def set_task_speed_limit_kbps(self, task_id: str, kbps: float) -> None:
        bps = int(max(0.0, kbps) * 1024.0)
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.speed_limit_bps = bps
            active = self._active.get(task_id)
            if active:
                active.task_limiter.set_rate(bps)
        self.storage.save_task(task)

    def verify_task_sha256(self, task_id: str) -> Optional[str]:
        task = self.get_task(task_id)
        if not task or task.status != DownloadStatus.COMPLETED or not task.output_path.exists():
            return None
        digest = compute_sha256(task.output_path)
        task.sha256 = digest
        self.storage.save_task(task)
        self._emit_update(task)
        return digest

    def _finalize_active(self, task_id: str) -> None:
        with self._lock:
            self._active.pop(task_id, None)
        self._schedule_now()

    def _schedule_now(self) -> None:
        with self._lock:
            if self._shutdown_event.is_set():
                return
            max_conc = int(self.storage.get_setting("max_concurrent", 3) or 3)
            while len(self._active) < max_conc:
                queued = [
                    t for t in self._tasks.values()
                    if t.status == DownloadStatus.QUEUED and t.id not in self._active
                ]
                if not queued:
                    break
                # Oldest queued first (FIFO)
                queued.sort(key=lambda t: t.created_at)
                next_task = queued[0]
                runner = _ActiveDownload(next_task, self)
                self._active[next_task.id] = runner
                runner.thread = threading.Thread(target=runner.run, daemon=True)
                runner.thread.start()

    def _scheduler_loop(self) -> None:
        while not self._shutdown_event.wait(0.5):
            self._schedule_now()

    def shutdown(self, wait_timeout: float = 4.0) -> None:
        self._shutdown_event.set()
        with self._lock:
            actives = list(self._active.values())
            for act in actives:
                act.stop_event.set()
        deadline = time.monotonic() + wait_timeout
        for act in actives:
            if act.thread and act.thread.is_alive():
                remaining = max(0.1, deadline - time.monotonic())
                act.thread.join(timeout=remaining)
        self.storage.close()
