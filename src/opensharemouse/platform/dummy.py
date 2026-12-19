"""A fake backend for tests and for trying the network side without hooks.

It never captures real input.  Injected events are logged and recorded in
`self.events`; tests drive it by calling the handler methods directly.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

from ..geometry import Rect
from .base import Backend, InputHandler

log = logging.getLogger("opensharemouse.dummy")


class DummyBackend(Backend):
    os_name = "dummy"

    def __init__(self, screens: Optional[list[Rect]] = None, os_name: str = "dummy"):
        self.os_name = os_name
        self._screens = screens or [Rect(0, 0, 1920, 1080)]
        self.handler: Optional[InputHandler] = None
        self.events: list[tuple] = []
        self.pos = (960.0, 540.0)
        self.captured = False
        self._clip = ""
        self._clip_files = None
        self._formats: dict = {}
        self._clip_seq = 0
        self._lock = threading.Lock()
        self.locked = False
        self.drag_paths = None       # tests: files "being dragged" here

    def _record(self, *ev) -> None:
        with self._lock:
            self.events.append(ev)
        log.info("inject %s", ev)

    def start(self, handler: InputHandler) -> None:
        self.handler = handler

    def stop(self) -> None:
        pass

    def drag_files(self, x, y):
        return list(self.drag_paths) if self.drag_paths else None

    def cancel_drag(self, origin) -> None:
        self.drag_paths = None
        self._record("cancel_drag", origin and (round(origin[0]), round(origin[1])))

    def start_drag(self, paths, x, y, done=None, native=False) -> None:
        self._record("start_drag", list(paths))
        self.drag_native = native
        self.drag_done = done

    def trash(self, paths) -> bool:
        self._record("trash", list(paths))
        return True

    def user_active(self) -> None:
        self._record("active")

    def keep_awake(self, on) -> None:
        self._record("keep_awake", on)

    def screen_locked(self) -> bool:
        return self.locked

    def screens(self):
        return list(self._screens)

    def cursor_pos(self):
        return self.pos

    def begin_capture(self) -> None:
        self.captured = True

    def end_capture(self, x, y) -> None:
        self.captured = False
        self.pos = (x, y)

    def show_locator(self, spot, arrows, follow) -> None:
        self._record("locator", spot and (round(spot[0]), round(spot[1])), len(arrows))

    def warp_cursor(self, x, y) -> None:
        self.pos = (x, y)
        self._record("warp", round(x), round(y))

    def inject_move(self, x, y, dx, dy) -> None:
        self.pos = (x, y)
        self._record("move", round(x), round(y))

    def inject_button(self, button, down) -> None:
        self._record("button", button, down)

    def inject_wheel(self, dx, dy) -> None:
        self._record("wheel", dx, dy)

    def inject_key(self, name, down) -> None:
        self._record("key", name, down)

    def clipboard_seq(self) -> int:
        return self._clip_seq

    def get_clipboard_text(self):
        return self._clip

    def set_clipboard_text(self, text) -> None:
        self._clip, self._clip_files, self._formats = text, None, {}
        self._clip_seq += 1
        self._record("clipboard", text)

    def get_clipboard_formats(self):
        return dict(self._formats)

    def set_clipboard_formats(self, formats) -> None:
        self._clip, self._clip_files = formats.get("text") or "", None
        self._formats = {k: v for k, v in formats.items() if k != "text"}
        self._clip_seq += 1
        self._record("clipboard_formats", dict(formats))

    def get_clipboard_files(self):
        return self._clip_files

    def set_clipboard_files(self, paths) -> None:
        self._clip, self._clip_files, self._formats = "", list(paths), {}
        self._clip_seq += 1
        self._record("clipboard_files", list(paths))

    # test helper: simulate the user copying something
    def user_copies(self, text: str, **formats) -> None:
        self._clip, self._clip_files, self._formats = text, None, formats
        self._clip_seq += 1

    def user_copies_files(self, paths) -> None:
        self._clip, self._clip_files, self._formats = "", list(paths), {}
        self._clip_seq += 1
