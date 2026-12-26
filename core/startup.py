"""Windows startup registry helper (HKCU Run) and single-instance mutex."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

APP_RUN_NAME = "MedhatDownloadManager"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_launch_command(minimized: bool = True) -> str:
    """Return the command line registered in Windows startup."""
    flag = " --minimized" if minimized else ""
    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        return f'"{exe}"{flag}'
    script = str(Path(__file__).resolve().parent.parent / "main.py")
    py_exe = Path(sys.executable)
    pyw = py_exe.with_name("pythonw.exe")
    runner = str(pyw if pyw.exists() else py_exe)
    return f'"{runner}" "{script}"{flag}'


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_RUN_NAME)
            return bool(val)
    except OSError:
        return False


def set_autostart(enabled: bool, command: Optional[str] = None) -> bool:
    """Enable or disable launching Medhat Download Manager at Windows login."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                cmd = command or get_launch_command(minimized=True)
                winreg.SetValueEx(key, APP_RUN_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def acquire_single_instance_mutex(name: str = "Local\\MedhatDownloadManager_Mutex"):
    """Acquire a Windows named mutex. Returns (handle, is_primary)."""
    if sys.platform != "win32":
        return (None, True)
    import ctypes

    kernel32 = ctypes.windll.kernel32
    ERROR_ALREADY_EXISTS = 183
    handle = kernel32.CreateMutexW(None, False, name)
    already_exists = kernel32.GetLastError() == ERROR_ALREADY_EXISTS
    return (handle, not already_exists)
