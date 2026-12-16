from __future__ import annotations

import sys

from .base import Backend


def create_backend(kind: str = "auto") -> Backend:
    if kind == "auto":
        kind = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "")
    if kind == "windows":
        from .windows import WindowsBackend
        return WindowsBackend()
    if kind == "macos":
        from .macos import MacBackend
        return MacBackend()
    if kind == "dummy":
        from .dummy import DummyBackend
        return DummyBackend()
    raise SystemExit(f"Unsupported platform {sys.platform!r}. "
                     "OpenShareMouse currently supports Windows and macOS.")
