"""The shared layout: every computer's monitors placed on one big canvas.

Each machine reports its monitors in its own coordinates (pixels on Windows,
points on macOS).  The layout stores, per machine, where the top-left corner of
that machine's monitor group sits on the shared canvas.  The pointer moves from
one machine to another only where their monitors actually touch on the canvas.

The layout is versioned and synced to every connected machine; the newest
version wins, so it can be edited from any of them.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from .geometry import Rect, bbox, clamp

# how far (canvas units) we look past an edge for a neighbouring monitor;
# tolerates small gaps left when arranging by hand
REACH = 24
_STEP = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}


def empty_layout() -> dict:
    return {"name": "My layout", "version": 0, "by": "", "pos": {}}


def is_valid(layout: object) -> bool:
    return (isinstance(layout, dict) and isinstance(layout.get("pos"), dict)
            and isinstance(layout.get("version"), int))


def newer(a: dict, b: dict) -> bool:
    """True if layout `a` should replace layout `b`."""
    return (a.get("version", 0), a.get("by", "")) > (b.get("version", 0), b.get("by", ""))


def normalize(screens: Sequence[Rect]) -> List[Rect]:
    """Screens shifted so the group's bounding box starts at (0, 0)."""
    b = bbox(screens)
    return [Rect(s.x - b.x, s.y - b.y, s.w, s.h) for s in screens]


def place_missing(layout: dict, machines: Dict[str, Sequence[Rect]], order: Sequence[str]) -> bool:
    """Give machines without a position a default spot to the right of
    everything already placed. Returns True if the layout changed."""
    pos = layout["pos"]
    changed = False
    for mid in order:
        if mid in pos or mid not in machines or not machines[mid]:
            continue
        placed = [(m, p) for m, p in pos.items() if m in machines and machines[m]]
        if not placed:
            pos[mid] = [0, 0]
        else:
            right = max(p[0] + bbox(machines[m]).w for m, p in placed)
            top = min(p[1] for _, p in placed)
            pos[mid] = [right, top]
        changed = True
    return changed


class World:
    """Global geometry for the machines that are currently reachable."""

    def __init__(self, machines: Dict[str, Sequence[Rect]], pos: Dict[str, Sequence[float]]):
        self.machines = {m: list(s) for m, s in machines.items() if s and m in pos}
        self._origin = {m: (bbox(s).x, bbox(s).y) for m, s in self.machines.items()}
        self._pos = {m: (float(pos[m][0]), float(pos[m][1])) for m in self.machines}
        self._global = {m: [Rect(r.x - self._origin[m][0] + self._pos[m][0],
                                 r.y - self._origin[m][1] + self._pos[m][1], r.w, r.h)
                            for r in s] for m, s in self.machines.items()}

    def __len__(self) -> int:
        return len(self.machines)

    def to_global(self, mid: str, x: float, y: float) -> Tuple[float, float]:
        ox, oy = self._origin[mid]
        px, py = self._pos[mid]
        return x - ox + px, y - oy + py

    def to_local(self, mid: str, gx: float, gy: float) -> Tuple[float, float]:
        ox, oy = self._origin[mid]
        px, py = self._pos[mid]
        return gx - px + ox, gy - py + oy

    def find_neighbor(self, mid: str, x: float, y: float, side: str,
                      inset: int = 1) -> Optional[Tuple[str, float, float]]:
        """From local point (x, y) on machine `mid`, heading toward `side`:
        which other machine's monitor is there, and where (in its local
        coordinates) should the pointer land?"""
        if mid not in self.machines:
            return None
        sx, sy = _STEP[side]
        gx, gy = self.to_global(mid, x, y)
        for d in range(1, REACH + 1):
            px, py = gx + sx * d, gy + sy * d
            for other, rects in self._global.items():
                if other == mid:
                    continue
                if any(r.contains(px, py) for r in rects):
                    lx, ly = self.to_local(other, px + sx * inset, py + sy * inset)
                    lx, ly = clamp(self.machines[other], lx, ly)
                    return other, lx, ly
        return None
