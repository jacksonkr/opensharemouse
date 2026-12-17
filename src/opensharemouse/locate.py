"""Gestures that ask "where is my pointer?": shake the mouse, tap Ctrl twice,
or press Esc twice.  Pure logic (no OS calls) so it can run on the hook thread.
"""

from __future__ import annotations

import time
from typing import Callable, List, Optional

DOUBLE_TAP = 0.5      # max seconds between the two taps
TAP_HOLD = 0.35       # a "tap" is released within this time
SHAKE_SEGMENT = 50    # px of travel in one direction that counts as a stroke
SHAKE_STROKES = 4     # direction reversals (5 strokes) needed ...
SHAKE_WINDOW = 0.9    # ... within this many seconds
COOLDOWN = 1.2        # ignore new gestures for a moment after one fired


class Gestures:
    def __init__(self, enabled: Callable[[str], bool],
                 clock: Callable[[], float] = time.monotonic):
        """`enabled(kind)` says whether "shake", "ctrl" or "esc" is switched on."""
        self.enabled = enabled
        self.clock = clock
        self._last_fire = -1e9
        # double taps
        self._tap_key: Optional[str] = None     # "ctrl" / "esc" of the first tap
        self._tap_time = 0.0
        self._ctrl_down_at: Optional[float] = None
        self._other_key = False
        # shake
        self._dir = 0
        self._run = 0.0
        self._reversals: List[float] = []   # times of alternating strokes
        self._stroke_dir = 0

    def _fire(self) -> bool:
        now = self.clock()
        if now - self._last_fire < COOLDOWN:
            return False
        self._last_fire = now
        self._reversals.clear()
        self._tap_key = None
        return True

    # -- keys --------------------------------------------------------------
    def key(self, name: str, down: bool, repeat: bool = False) -> bool:
        """Feed every key event; True when a double tap just completed."""
        now = self.clock()
        if repeat:
            return False
        if name in ("ctrl_l", "ctrl_r"):
            if down:
                self._ctrl_down_at = now
                self._other_key = False
                return False
            held = now - self._ctrl_down_at if self._ctrl_down_at is not None else 1e9
            self._ctrl_down_at = None
            if self._other_key or held > TAP_HOLD:   # Ctrl+C etc. is not a tap
                self._tap_key = None
                return False
            return self._tap("ctrl", now)
        if not down:
            return False
        self._other_key = True
        if name == "escape":
            return self._tap("esc", now)
        self._tap_key = None
        return False

    def _tap(self, kind: str, now: float) -> bool:
        if not self.enabled(kind):
            self._tap_key = None
            return False
        if self._tap_key == kind and now - self._tap_time <= DOUBLE_TAP:
            return self._fire()
        self._tap_key = kind
        self._tap_time = now
        return False

    # -- mouse -------------------------------------------------------------
    def move(self, dx: float, dy: float) -> bool:
        """Feed relative movement; True when the mouse was just shaken
        (several quick left-right strokes; small jitter is ignored)."""
        if not dx or not self.enabled("shake"):
            return False
        now = self.clock()
        d = 1 if dx > 0 else -1
        if d != self._dir:
            self._dir = d
            self._run = 0.0
        self._run += abs(dx)
        if self._run >= SHAKE_SEGMENT and self._stroke_dir != d:
            self._stroke_dir = d                 # a full stroke the other way
            self._reversals = [t for t in self._reversals if now - t <= SHAKE_WINDOW]
            self._reversals.append(now)
            if len(self._reversals) > SHAKE_STROKES:
                return self._fire()
        return False
