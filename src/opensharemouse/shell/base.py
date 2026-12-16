"""The app shell: the visible part of OpenShareMouse outside the settings page
(tray icon on Windows, Dock icon on macOS)."""

from __future__ import annotations

import threading
from typing import Callable, Tuple


class Shell:
    def __init__(self, *, status: Callable[[], Tuple[str, str]], open_ui: Callable[[], None],
                 go_home: Callable[[], None], restart: Callable[[], None],
                 quit: Callable[[], None]):
        self.status = status      # -> ("connected" | "connecting", tooltip text)
        self.open_ui = open_ui
        self.go_home = go_home
        self.restart = restart
        self.quit = quit

    def run(self, done: threading.Event) -> None:
        """Block until `done` is set. Runs on the main thread."""
        while not done.wait(0.5):
            pass
