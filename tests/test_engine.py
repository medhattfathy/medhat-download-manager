"""End-to-end automated tests for Medhat Download Manager core engine."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests

from core.engine import DownloadManager, probe_url
from core.local_api import LocalAPIServer
from core.media_engine import _build_format_options, is_streaming_url
from core.models import DownloadStatus
from core.storage import Storage
from core.utils import compute_sha256, sanitize_filename


def _make_payload(size: int) -> bytes:
    # Deterministic pseudo-random-ish pattern that catches any byte ordering bugs
    block = bytearray(256)
    for i in range(256):
        block[i] = (i * 37 + 13) & 0xFF
    out = bytearray()
    seed = 0
    while len(out) < size:
        out.extend(((b + seed) & 0xFF) for b in block)
        seed = (seed + 7) & 0xFF
    return bytes(out[:size])


class _TestHTTPServer:
    def __init__(self, payload: bytes, chunk_delay: float = 0.0) -> None:
        self.payload = payload
        self.etag = f'"{hashlib.md5(payload).hexdigest()}"'
        self.chunk_delay = chunk_delay
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_HEAD(self):
                if self.path.startswith("/range/"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(parent.payload)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("ETag", parent.etag)
                    self.send_header("Content-Disposition", 'attachment; filename="archive.zip"')
                    self.send_header("Content-Type", "application/zip")
                    self.end_headers()
                elif self.path.startswith("/norange/"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(parent.payload)))
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_GET(self):
                if self.path.startswith("/range/"):
                    rng = self.headers.get("Range")
                    if rng:
                        m = re.match(r"bytes=(\d+)-(\d*)", rng)
                        if m:
                            start = int(m.group(1))
                            end = int(m.group(2)) if m.group(2) else len(parent.payload) - 1
                            end = min(end, len(parent.payload) - 1)
                            if start >= len(parent.payload):
                                self.send_response(416)
                                self.send_header("Content-Range", f"bytes */{len(parent.payload)}")
                                self.end_headers()
                                return
                            data = parent.payload[start : end + 1]
                            self.send_response(206)
                            self.send_header("Accept-Ranges", "bytes")
                            self.send_header("ETag", parent.etag)
                            self.send_header("Content-Type", "application/zip")
                            self.send_header("Content-Disposition", 'attachment; filename="archive.zip"')
                            self.send_header("Content-Range", f"bytes {start}-{end}/{len(parent.payload)}")
                            self.send_header("Content-Length", str(len(data)))
                            self.end_headers()
                            self._stream(data)
                            return
                    self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("ETag", parent.etag)
                    self.send_header("Content-Length", str(len(parent.payload)))
                    self.end_headers()
                    self._stream(parent.payload)
                elif self.path.startswith("/norange/"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(parent.payload)))
                    self.send_header("Content-Type", "application/octet-stream")
                    self.end_headers()
                    self._stream(parent.payload)
                elif self.path.startswith("/attachment.php"):
                    if "session=ok" in (self.headers.get("Cookie") or ""):
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(parent.payload)))
                        self.send_header("Content-Type", "application/x-rar-compressed")
                        self.send_header("Content-Disposition", 'attachment; filename="test.rar"')
                        self.end_headers()
                        self._stream(parent.payload)
                    else:
                        body = b"<html><body>Please login first</body></html>"
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.end_headers()
                        self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def _stream(self, data: bytes):
                step = 32 * 1024
                for i in range(0, len(data), step):
                    try:
                        self.wfile.write(data[i : i + step])
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        return
                    if parent.chunk_delay > 0:
                        time.sleep(parent.chunk_delay)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def range_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/range/file.zip"

    @property
    def norange_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/norange/stream.bin"


def _wait_until(cond, timeout: float = 20.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(interval)
    return False


class DownloadEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.db_path = self.tmp_path / "test.db"
        self.save_dir = self.tmp_path / "downloads"
        self.payload = _make_payload(2 * 1024 * 1024 + 1337)  # ~2 MB odd size
        self.expected_sha = hashlib.sha256(self.payload).hexdigest()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_sanitize_filename(self) -> None:
        self.assertEqual(sanitize_filename('my:bad*file?.zip'), "my_bad_file_.zip")
        self.assertEqual(sanitize_filename("CON.txt"), "_CON.txt")

    def test_streaming_url_detection_and_formats(self) -> None:
        self.assertTrue(is_streaming_url("https://www.youtube.com/watch?v=CSJrUqUYOQE"))
        self.assertTrue(is_streaming_url("https://youtu.be/CSJrUqUYOQE"))
        self.assertTrue(is_streaming_url("https://vimeo.com/123456"))
        self.assertTrue(is_streaming_url("https://www.tiktok.com/@user/video/123"))
        self.assertTrue(is_streaming_url("https://cdn.example.com/hls/master.m3u8?token=abc"))
        self.assertTrue(is_streaming_url("https://cdn.example.com/dash/video.mpd"))
        self.assertFalse(is_streaming_url("https://example.com/archive.zip"))
        self.assertFalse(is_streaming_url("https://www.youtube.com/"))

        fmt_mp3, pps_mp3, _, _ = _build_format_options("audio_mp3", has_ffmpeg=True)
        self.assertEqual(fmt_mp3, "bestaudio/best")
        self.assertEqual(pps_mp3[0]["preferredcodec"], "mp3")

        fmt_best, _, merge_best, sort_best = _build_format_options("best", has_ffmpeg=True)
        self.assertEqual(fmt_best, "bv*+ba/b")
        self.assertEqual(merge_best, "mp4")
        self.assertEqual(sort_best[0], "res")

        fmt_720, _, merge_720, sort_720 = _build_format_options("720", has_ffmpeg=True)
        self.assertEqual(fmt_720, "bv*+ba/b")
        self.assertEqual(merge_720, "mp4")
        self.assertEqual(sort_720[0], "res:720")

        fmt_1080, _, merge_1080, sort_1080 = _build_format_options("1080", has_ffmpeg=True)
        self.assertEqual(fmt_1080, "bv*+ba/b")
        self.assertEqual(merge_1080, "mp4")
        self.assertEqual(sort_1080[0], "res:1080")

        fmt_720_noff, _, merge_720_noff, _ = _build_format_options("720", has_ffmpeg=False)
        self.assertNotIn("+", fmt_720_noff)
        self.assertIsNone(merge_720_noff)

    def test_media_db_schema_migration(self) -> None:
        import sqlite3
        legacy_db = self.tmp_path / "legacy.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.execute(
            """
            CREATE TABLE downloads (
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
                headers_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        conn.execute(
            "INSERT INTO downloads (id, url, save_dir, filename, created_at) VALUES (?, ?, ?, ?, ?)",
            ("old1", "https://example.com/a.zip", str(self.save_dir), "a.zip", 1.0),
        )
        conn.commit()
        conn.close()

        st = Storage(legacy_db)
        tasks = st.load_all_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertFalse(tasks[0].is_media)
        self.assertEqual(tasks[0].media_format, "best")
        st.close()

    def test_multisegment_download_and_sha256(self) -> None:
        srv = _TestHTTPServer(self.payload)
        srv.start()
        mgr = DownloadManager(Storage(self.db_path))
        try:
            info = probe_url(srv.range_url)
            self.assertTrue(info["supports_range"])
            self.assertEqual(info["total_size"], len(self.payload))
            self.assertEqual(info["filename"], "archive.zip")

            task = mgr.add_download(srv.range_url, save_dir=str(self.save_dir), connections=8)
            ok = _wait_until(lambda: task.status == DownloadStatus.COMPLETED, timeout=15)
            self.assertTrue(ok, f"Task did not complete: {task.status} / {task.error_msg}")
            self.assertEqual(task.sha256, self.expected_sha)
            self.assertEqual(compute_sha256(task.output_path), self.expected_sha)
            self.assertEqual(task.category, "Compressed")
            self.assertGreaterEqual(len(task.segments), 4)
        finally:
            mgr.shutdown()
            srv.stop()

    def test_pause_resume_and_persistence_reload(self) -> None:
        srv = _TestHTTPServer(self.payload, chunk_delay=0.04)
        srv.start()
        mgr = DownloadManager(Storage(self.db_path))
        try:
            task = mgr.add_download(srv.range_url, save_dir=str(self.save_dir), connections=4)
            started = _wait_until(lambda: task.downloaded >= 128 * 1024, timeout=10)
            self.assertTrue(started, "Download never made initial progress")

            mgr.pause_task(task.id)
            paused = _wait_until(lambda: task.status == DownloadStatus.PAUSED, timeout=10)
            self.assertTrue(paused, f"Failed to pause: {task.status}")
            saved_bytes = task.downloaded
            self.assertGreater(saved_bytes, 0)
            self.assertLess(saved_bytes, len(self.payload))
            task_id = task.id
        finally:
            mgr.shutdown()

        # Re-open a brand new DownloadManager from the same SQLite database
        srv.chunk_delay = 0.0
        mgr2 = DownloadManager(Storage(self.db_path))
        try:
            reloaded = mgr2.get_task(task_id)
            self.assertIsNotNone(reloaded)
            self.assertEqual(reloaded.status, DownloadStatus.PAUSED)
            mgr2.resume_task(task_id)
            ok = _wait_until(lambda: reloaded.status == DownloadStatus.COMPLETED, timeout=15)
            self.assertTrue(ok, f"Resume failed: {reloaded.status} / {reloaded.error_msg}")
            self.assertEqual(compute_sha256(reloaded.output_path), self.expected_sha)
        finally:
            mgr2.shutdown()
            srv.stop()

    def test_norange_fallback_and_duplicate_naming(self) -> None:
        small = _make_payload(600 * 1024)
        expected = hashlib.sha256(small).hexdigest()
        srv = _TestHTTPServer(small)
        srv.start()
        mgr = DownloadManager(Storage(self.db_path))
        try:
            t1 = mgr.add_download(srv.norange_url, save_dir=str(self.save_dir), connections=8)
            self.assertTrue(_wait_until(lambda: t1.status == DownloadStatus.COMPLETED, timeout=10))
            self.assertFalse(t1.supports_range)
            self.assertEqual(len(t1.segments), 1)
            self.assertEqual(compute_sha256(t1.output_path), expected)

            # Second download of same filename should become "stream (1).bin"
            t2 = mgr.add_download(srv.norange_url, save_dir=str(self.save_dir), connections=4)
            self.assertTrue(_wait_until(lambda: t2.status == DownloadStatus.COMPLETED, timeout=10))
            self.assertNotEqual(t1.filename, t2.filename)
            self.assertIn("(1)", t2.filename)

            # Clear completed should remove entries from list while keeping files on disk
            cleared = mgr.clear_completed()
            self.assertEqual(cleared, 2)
            self.assertEqual(len(mgr.list_tasks()), 0)
            self.assertTrue(t1.output_path.exists())
            self.assertTrue(t2.output_path.exists())
        finally:
            mgr.shutdown()
            srv.stop()

    def test_forum_attachment_html_and_cookie_scrub(self) -> None:
        small = _make_payload(64 * 1024)
        expected = hashlib.sha256(small).hexdigest()
        srv = _TestHTTPServer(small)
        srv.start()
        mgr = DownloadManager(Storage(self.db_path))
        att_url = f"http://127.0.0.1:{srv.port}/attachment.php?attachmentid=4808"
        try:
            # Without cookie -> returns HTML login page -> MUST NOT route to yt-dlp
            t_fail = mgr.add_download(att_url, save_dir=str(self.save_dir), filename="test.rar")
            self.assertTrue(_wait_until(lambda: t_fail.status == DownloadStatus.ERROR, timeout=10))
            self.assertFalse(t_fail.is_media)
            self.assertIn("webpage", t_fail.error_msg.lower())
            self.assertNotIn("Unsupported URL", t_fail.error_msg)

            # With session cookie -> downloads cleanly AND scrubs Cookie after completion
            t_ok = mgr.add_download(
                att_url,
                save_dir=str(self.save_dir),
                filename="test_auth.rar",
                headers={"Cookie": "session=ok"},
            )
            self.assertTrue(_wait_until(lambda: t_ok.status == DownloadStatus.COMPLETED, timeout=10))
            self.assertEqual(compute_sha256(t_ok.output_path), expected)
            self.assertNotIn("Cookie", t_ok.headers)
        finally:
            mgr.shutdown()
            srv.stop()

    def test_speed_limit_throttling(self) -> None:
        data = _make_payload(512 * 1024)  # 512 KB
        srv = _TestHTTPServer(data)
        srv.start()
        mgr = DownloadManager(Storage(self.db_path))
        try:
            # Cap at 512 KB/s -> should take noticeably longer than unthrottled (~0.02s)
            t0 = time.monotonic()
            task = mgr.add_download(
                srv.range_url,
                save_dir=str(self.save_dir),
                connections=2,
                speed_limit_kbps=400,
            )
            self.assertTrue(_wait_until(lambda: task.status == DownloadStatus.COMPLETED, timeout=15))
            elapsed = time.monotonic() - t0
            self.assertGreaterEqual(elapsed, 0.85, f"Throttling too fast: {elapsed:.2f}s")
            self.assertEqual(task.downloaded, len(data))
        finally:
            mgr.shutdown()
            srv.stop()

    def test_local_api_bridge_auth(self) -> None:
        srv = _TestHTTPServer(_make_payload(128 * 1024))
        srv.start()
        mgr = DownloadManager(Storage(self.db_path))
        mgr.storage.set_setting("default_save_dir", str(self.save_dir))
        api = LocalAPIServer(mgr, port=17991)
        self.assertTrue(api.start())
        try:
            token = mgr.storage.get_setting("browser_api_token")
            r_health = requests.get("http://127.0.0.1:17991/api/health", timeout=5)
            self.assertEqual(r_health.status_code, 200)
            self.assertTrue(r_health.json()["ok"])

            r_unauth = requests.post(
                "http://127.0.0.1:17991/api/add",
                json={"url": srv.range_url},
                timeout=5,
            )
            self.assertEqual(r_unauth.status_code, 401)

            r_auth = requests.post(
                "http://127.0.0.1:17991/api/add",
                headers={"X-Medhat-Token": token},
                json={"url": srv.range_url, "start_now": True},
                timeout=5,
            )
            self.assertEqual(r_auth.status_code, 200)
            tid = r_auth.json()["id"]
            task = mgr.get_task(tid)
            self.assertTrue(_wait_until(lambda: task.status == DownloadStatus.COMPLETED, timeout=10))
        finally:
            api.stop()
            mgr.shutdown()
            srv.stop()


if __name__ == "__main__":
    unittest.main()
