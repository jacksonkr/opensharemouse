"""The app shell: the visible part of OpenShareMouse outside the settings page
(tray icon on Windows, Dock icon on macOS)."""

from __future__ import annotations

import threading
import webbrowser
from typing import Callable, Tuple

from .. import DONATE_URL


class Shell:
    def __init__(self, *, status: Callable[[], Tuple[str, str]], open_ui: Callable[[], None],
                 go_home: Callable[[], None], restart: Callable[[], None],
                 quit: Callable[[], None]):
        self.status = status      # -> ("connected" | "connecting", tooltip text)
        self.open_ui = open_ui
        self.go_home = go_home
        self.restart = restart
        self.quit = quit

    def donate(self) -> None:
        webbrowser.open(DONATE_URL)

    def run(self, done: threading.Event) -> None:
        """Block until `done` is set. Runs on the main thread."""
        while not done.wait(0.5):
            pass
