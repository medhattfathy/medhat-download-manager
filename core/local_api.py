"""Localhost-only HTTP bridge for companion browser extension integration."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from .engine import DownloadManager
from .utils import is_valid_url


class _BridgeHandler(BaseHTTPRequestHandler):
    manager: DownloadManager
    token: str
    on_added: Optional[Callable[[str], None]] = None
    on_show: Optional[Callable[[], None]] = None

    def log_message(self, format: str, *args) -> None:
        # Silence default stderr logging
        return

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        auth = self.headers.get("X-Medhat-Token", "")
        if not self.token or auth != self.token:
            self._send_json(401, {"ok": False, "error": "Invalid or missing token"})
            return False
        return True

    def do_GET(self) -> None:
        if self.path == "/api/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "app": "Medhat Download Manager",
                    "version": "1.0.0",
                },
            )
            return
        if self.path == "/api/downloads":
            if not self._check_auth():
                return
            items = [
                {
                    "id": t.id,
                    "filename": t.filename or t.url,
                    "status": t.status.value,
                    "progress": round(t.progress, 1),
                    "total_size": t.total_size,
                    "downloaded": t.downloaded,
                    "speed_bps": round(t.speed_bps, 1),
                }
                for t in self.manager.list_tasks()[:50]
            ]
            self._send_json(200, {"ok": True, "downloads": items})
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        if self.path == "/api/show":
            if not self._check_auth():
                return
            if self.on_show:
                self.on_show()
            self._send_json(200, {"ok": True})
            return
        if self.path != "/api/add":
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        if not self._check_auth():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 64 * 1024:
                self._send_json(400, {"ok": False, "error": "Invalid body length"})
                return
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json(400, {"ok": False, "error": "Invalid JSON body"})
            return

        url = str(data.get("url", "")).strip()
        if not is_valid_url(url):
            self._send_json(400, {"ok": False, "error": "Only http:// and https:// URLs are allowed"})
            return

        filename = data.get("filename") or None
        referer = data.get("referer") or None
        origin = data.get("origin") or None
        user_agent = data.get("user_agent") or None
        cookie = data.get("cookie") or None
        media_format = str(data.get("media_format") or "best").strip() or "best"
        headers = {}
        if isinstance(referer, str) and is_valid_url(referer):
            headers["Referer"] = referer
        if isinstance(origin, str) and is_valid_url(origin):
            headers["Origin"] = origin
        if isinstance(user_agent, str):
            ua_clean = user_agent.replace("\r", "").replace("\n", "").strip()
            if 0 < len(ua_clean) <= 512:
                headers["User-Agent"] = ua_clean
        if isinstance(cookie, str):
            ck_clean = cookie.replace("\r", "").replace("\n", "").strip()
            if 0 < len(ck_clean) <= 16384:
                headers["Cookie"] = ck_clean

        try:
            task = self.manager.add_download(
                url=url,
                filename=str(filename) if filename else None,
                start_now=bool(data.get("start_now", True)),
                headers=headers,
                media_format=media_format,
            )
            if self.on_added:
                self.on_added(task.id)
            self._send_json(200, {"ok": True, "id": task.id})
        except Exception as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})


class LocalAPIServer:
    def __init__(
        self,
        manager: DownloadManager,
        port: int = 17890,
        on_added: Optional[Callable[[str], None]] = None,
        on_show: Optional[Callable[[], None]] = None,
    ) -> None:
        self.manager = manager
        self.port = int(port)
        self.on_added = on_added
        self.on_show = on_show
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        if self._server is not None:
            return True
        token = str(self.manager.storage.get_setting("browser_api_token", ""))
        handler_cls = type(
            "BoundBridgeHandler",
            (_BridgeHandler,),
            {
                "manager": self.manager,
                "token": token,
                "on_added": staticmethod(self.on_added) if self.on_added else None,
                "on_show": staticmethod(self.on_show) if self.on_show else None,
            },
        )
        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", self.port), handler_cls)
            self._server.daemon_threads = True
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
            return True
        except OSError:
            self._server = None
            return False

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
            self._thread = None
