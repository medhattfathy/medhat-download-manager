# Medhat Download Manager

A free, clean-room, open-source multi-connection download manager for Windows built with Python & CustomTkinter.

## Features
- **Multi-Connection Segmented Downloads (1–16 parallel streams)** using HTTP `Range` requests with **dynamic work-stealing** so finished connections help finish the slowest segment.
- **True Pause & Resume** across app restarts, backed by SQLite + `.part` temp files and `ETag` / `Last-Modified` validation.
- **Video & Streaming Support (`yt-dlp` + bundled `ffmpeg`)**:
  - Supports **YouTube, Vimeo, TikTok, Instagram, X/Twitter, Facebook, Twitch, Dailymotion, SoundCloud, Reddit**, plus general websites and unencrypted **HLS (`.m3u8`) / DASH (`.mpd`)** streams.
  - Choose quality: `Best (MP4)`, `1080p`, `720p`, `480p`, `360p`, `Audio Only (MP3 / M4A)`.
  - Automatically falls back to `yt-dlp` when a URL returns HTML or rejects simple probes.
  - *(Note: DRM-protected content and access-control bypassing are not supported.)*
- **Speed Limiter** (global & per-download token-bucket throttling).
- **Queue Manager** with configurable max concurrent downloads & **Clear Completed** button (keeps files on disk).
- **Auto Categories** (`Video`, `Music`, `Compressed`, `Programs`, `Documents`, `Images`, `Other`), live search & filters.
- **Live Segment Map & SHA-256 Verification** in the Details dialog.
- **System Tray & Windows Auto-Start** (`pystray`): closes to tray to keep catching downloads, single-instance guard, optional launch minimized at Windows startup.
- **Dark / Light Mode** toggle & **Clipboard URL Monitor**.
- **Companion Browser Extension (Chrome / Edge MV3 — v1.3.0)** in `browser_extension/`:
  - **Auto-intercepts browser downloads** (with ON/OFF toggle) and hands them off cleanly to Medhat DM.
  - **Floating Download button** over videos across websites (Shadow DOM isolated, quality dropdown, auto-hides in fullscreen).
  - **Network stream sniffer** (`webRequest`) with `Content-Range` handling and **Detected Videos on This Tab** popup list.
  - Right-click menu: *"Download with Medhat Download Manager"*.
  - Authenticated localhost-only bridge (`127.0.0.1:17890`) with per-install API token.

## Quick Install (Windows 10/11 64-bit)
Download **`Medhat Download Manager.exe`** (and optionally **`browser_extension.zip`**) from the [Releases](../../releases) page:
1. Move `Medhat Download Manager.exe` to a permanent folder and run it (if SmartScreen warns for unsigned apps: *More info → Run anyway*).
2. Optional: Enable **"Start automatically with Windows (minimized in tray)"** in **Settings**.
3. Optional Browser Extension:
   - Extract `browser_extension.zip` to a permanent folder.
   - Open `chrome://extensions` (or `edge://extensions`) → enable **Developer mode** → **Load unpacked** → select `browser_extension`.
   - Copy your **API Token** from **Medhat Download Manager → Settings**, paste it into the extension popup, and click **Save Connection**.

## Run From Source
```powershell
pip install -r requirements.txt
python main.py
```

Optional CLI flags:
```powershell
python main.py --url "https://example.com/file.zip"
python main.py --minimized
```

## Run Automated Tests
```powershell
python -m unittest discover -s tests -v
```

## Build Standalone EXE
```powershell
python -m PyInstaller --noconfirm "Medhat Download Manager.spec"
```
