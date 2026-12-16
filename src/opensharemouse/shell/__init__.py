from __future__ import annotations

import logging
import sys
from pathlib import Path

from .base import Shell

log = logging.getLogger("opensharemouse")


def notify_user(title: str, message: str) -> None:
    """Tell the user something even when there is no console (non-blocking)."""
    log.warning("%s: %s", title, message)
    try:
        if sys.platform == "win32":
            import ctypes
            import threading
            threading.Thread(target=ctypes.windll.user32.MessageBoxW,
                             args=(None, message, title, 0x40), daemon=False).start()
        elif sys.platform == "darwin":
            import subprocess
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
            subprocess.Popen(["/usr/bin/osascript", "-e",
                              f'display alert "{esc(title)}" message "{esc(message)}"'])
    except Exception:
        pass


def create_shell(kind: str, icon_dir: Path, **callbacks) -> Shell:
    """kind: 'auto' (tray / Dock icon) or 'none' (console only)."""
    if kind == "auto":
        try:
            if sys.platform == "win32":
                from .windows import WindowsShell
                return WindowsShell(icon_dir, **callbacks)
            if sys.platform == "darwin":
                from .macos import MacShell
                return MacShell(icon_dir, **callbacks)
        except Exception:
            log.exception("status icon unavailable")
    return Shell(**callbacks)
