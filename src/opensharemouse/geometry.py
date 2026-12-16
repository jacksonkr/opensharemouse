"""Screen geometry helpers shared by every platform.

A machine's desktop is a list of monitor rectangles ``(x, y, w, h)`` in a
top-left-origin coordinate space (both Windows and macOS CoreGraphics use this).
Monitors do not have to form a rectangle, so "is the cursor at the right edge"
means "the pixel just right of it is not on any monitor".
"""

from __future__ import annotations

from typing import NamedTuple, Sequence

SIDES = ("left", "right", "top", "bottom")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}


class Rect(NamedTuple):
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom


def bbox(screens: Sequence[Rect]) -> Rect:
    left = min(s.x for s in screens)
    top = min(s.y for s in screens)
    right = max(s.right for s in screens)
    bottom = max(s.bottom for s in screens)
    return Rect(left, top, right - left, bottom - top)


def on_screen(screens: Sequence[Rect], x: float, y: float) -> bool:
    return any(s.contains(x, y) for s in screens)


def clamp(screens: Sequence[Rect], x: float, y: float) -> tuple[float, float]:
    """Return the closest point to (x, y) that lies on some monitor."""
    if on_screen(screens, x, y):
        return x, y
    best = None
    best_d = None
    for s in screens:
        cx = min(max(x, s.x), s.right - 1)
        cy = min(max(y, s.y), s.bottom - 1)
        d = (cx - x) ** 2 + (cy - y) ** 2
        if best_d is None or d < best_d:
            best, best_d = (cx, cy), d
    assert best is not None
    return best


_STEP = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}


def at_edge(screens: Sequence[Rect], x: float, y: float, side: str) -> bool:
    """True if (x, y) is on a monitor and one more pixel toward `side` is not."""
    if not on_screen(screens, x, y):
        return False
    sx, sy = _STEP[side]
    return not on_screen(screens, x + sx, y + sy)


def edge_fraction(screens: Sequence[Rect], x: float, y: float, side: str) -> float:
    """Where along the edge the cursor is, 0.0..1.0 over the whole desktop."""
    b = bbox(screens)
    if side in ("left", "right"):
        f = (y - b.y) / max(b.h - 1, 1)
    else:
        f = (x - b.x) / max(b.w - 1, 1)
    return min(max(f, 0.0), 1.0)


def point_on_edge(screens: Sequence[Rect], side: str, frac: float, inset: int = 1) -> tuple[float, float]:
    """A point `inset` pixels inside the given edge, at `frac` along it."""
    b = bbox(screens)
    frac = min(max(frac, 0.0), 1.0)
    if side in ("left", "right"):
        y = b.y + frac * (b.h - 1)
        x = b.x if side == "left" else b.right - 1
        x, y = clamp(screens, x, y)
        # walk to the real edge of the monitor we landed on
        while at_edge(screens, x, y, side) is False and on_screen(screens, x + _STEP[side][0], y):
            x += _STEP[side][0]
        x -= _STEP[side][0] * inset
    else:
        x = b.x + frac * (b.w - 1)
        y = b.y if side == "top" else b.bottom - 1
        x, y = clamp(screens, x, y)
        while at_edge(screens, x, y, side) is False and on_screen(screens, x, y + _STEP[side][1]):
            y += _STEP[side][1]
        y -= _STEP[side][1] * inset
    return clamp(screens, x, y)


def primary_center(screens: Sequence[Rect]) -> tuple[float, float]:
    s = screens[0]
    return s.x + s.w // 2, s.y + s.h // 2
