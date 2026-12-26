"""Entry point for Medhat Download Manager."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Ensure project root is importable regardless of working directory
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests

from core.startup import acquire_single_instance_mutex
from core.storage import Storage
from ui.app import MedhatDMApp


def _notify_existing_instance(initial_url: str = "") -> None:
    """Ask the already-running tray instance to show itself (and optionally add URL)."""
    try:
        st = Storage()
        port = int(st.get_setting("browser_api_port", 17890))
        token = str(st.get_setting("browser_api_token", ""))
        st.close()
        if not token:
            return
        headers = {"X-Medhat-Token": token}
        if initial_url:
            requests.post(
                f"http://127.0.0.1:{port}/api/add",
                headers=headers,
                json={"url": initial_url, "start_now": True},
                timeout=1.5,
            )
        requests.post(
            f"http://127.0.0.1:{port}/api/show",
            headers=headers,
            timeout=1.5,
        )
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Medhat Download Manager")
    parser.add_argument("--url", help="Optional initial URL to open in Add Download dialog", default="")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start hidden in the Windows system tray",
    )
    args = parser.parse_args()

    _mutex, is_primary = acquire_single_instance_mutex()
    if not is_primary:
        if not args.minimized:
            _notify_existing_instance(args.url)
        return

    app = MedhatDMApp(start_minimized=args.minimized)
    if args.url:
        app.after(250, lambda: app._open_add_dialog(initial_url=args.url))
    app.mainloop()


if __name__ == "__main__":
    main()
