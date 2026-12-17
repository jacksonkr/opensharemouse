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

    # -- crossing gaps and wrapping --------------------------------------------
    def _cast(self, gx: float, gy: float, dx: float, dy: float,
              exclude_start: bool = True) -> Optional[Tuple[str, float, float]]:
        """First monitor hit by the ray from global (gx, gy) along (dx, dy).
        Returns (machine, global entry x, global entry y)."""
        best = None
        for mid, rects in self._global.items():
            for r in rects:
                t = _ray_entry(gx, gy, dx, dy, r)
                if t is None or (exclude_start and t < 0.5):
                    continue
                if best is None or t < best[0]:
                    best = (t, mid)
        if best is None:
            return None
        t, mid = best
        return mid, gx + dx * t, gy + dy * t

    def _land(self, mid: str, gx: float, gy: float, dx: float, dy: float,
              inset: int) -> Tuple[str, float, float]:
        n = max(abs(dx), abs(dy)) or 1.0
        lx, ly = self.to_local(mid, gx + dx / n * inset, gy + dy / n * inset)
        lx, ly = clamp(self.machines[mid], lx, ly)
        return mid, lx, ly

    def find_target(self, mid: str, x: float, y: float, side: str,
                    direction: Tuple[float, float] = (0.0, 0.0), *, inset: int = 1,
                    jump_gaps: bool = False, wrap_x: bool = False,
                    wrap_y: bool = False) -> Optional[Tuple[str, float, float]]:
        """Where does the pointer go from local (x, y) on `mid`, pushed past `side`?

        1. a monitor touching that edge (any other machine)
        2. jump_gaps: the first monitor along the direction of travel
        3. wrap_x / wrap_y: back in from the opposite side of the whole layout
        The result may be `mid` itself (a jump or wrap onto its own monitors).
        """
        hit = self.find_neighbor(mid, x, y, side, inset)
        if hit or mid not in self.machines:
            return hit
        sx, sy = _STEP[side]
        gx, gy = self.to_global(mid, x, y)
        if jump_gaps:
            dx, dy = direction
            if dx * sx + dy * sy <= 0:          # not heading out of this edge
                dx, dy = sx, sy
            cast = self._cast(gx + sx * 0.5, gy + sy * 0.5, dx, dy)
            if cast:
                return self._land(cast[0], cast[1], cast[2], dx, dy, inset)
        if (wrap_x and side in ("left", "right")) or (wrap_y and side in ("top", "bottom")):
            b = bbox([r for rs in self._global.values() for r in rs])
            if side == "right":
                start = (b.x - 1, gy)
            elif side == "left":
                start = (b.right, gy)
            elif side == "bottom":
                start = (gx, b.y - 1)
            else:
                start = (gx, b.bottom)
            cast = self._cast(start[0], start[1], sx, sy, exclude_start=False)
            if cast:
                return self._land(cast[0], cast[1], cast[2], sx, sy, inset)
        return None


def _ray_entry(ox: float, oy: float, dx: float, dy: float, r: Rect) -> Optional[float]:
    """Distance t >= 0 at which the ray o + t*d enters rect r (slab method)."""
    tmin, tmax = 0.0, float("inf")
    for o, d, lo, hi in ((ox, dx, r.x, r.right), (oy, dy, r.y, r.bottom)):
        if abs(d) < 1e-9:
            if not lo <= o < hi:
                return None
            continue
        t1, t2 = (lo - o) / d, (hi - o) / d
        if t1 > t2:
            t1, t2 = t2, t1
        tmin, tmax = max(tmin, t1), min(tmax, t2)
        if tmin >= tmax:
            return None
    return tmin
