"""Status icons, drawn in pure Python (no image libraries needed).

A white mouse pointer with a badge:
  connected   - green circle with a check mark
  connecting  - amber circle with radio waves

Icons are rendered once and cached as PNG (macOS) / ICO (Windows) files.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import List, Sequence, Tuple

ICON_VERSION = 2
STATES = ("connected", "connecting")

# all shapes in unit coordinates (0..1), y down
_ARROW = [(0.10, 0.04), (0.10, 0.80), (0.27, 0.64), (0.39, 0.92), (0.51, 0.87),
          (0.39, 0.59), (0.62, 0.59)]
_BADGE_C = (0.72, 0.72)
_BADGE_R = 0.27
_GREEN = (46, 160, 67)
_AMBER = (219, 143, 18)
_WHITE = (255, 255, 255)
_BLACK = (20, 20, 20)


def _seg_dist(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _inside(px, py, poly) -> bool:
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > py) != (yj > py) and px < (xj - xi) * (py - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _poly_dist(px, py, poly) -> float:
    return min(_seg_dist(px, py, *poly[i], *poly[(i + 1) % len(poly)]) for i in range(len(poly)))


def _sample(x: float, y: float, state: str, stroke: float = 0.035):
    """Color at unit point (x, y), or None for transparent."""
    cx, cy = _BADGE_C
    d = math.hypot(x - cx, y - cy)
    if d <= _BADGE_R:
        if d > _BADGE_R - 0.035:
            return _WHITE  # ring separating badge from pointer
        if state == "connected":
            if (_seg_dist(x, y, 0.595, 0.725, 0.685, 0.815) < 0.042
                    or _seg_dist(x, y, 0.685, 0.815, 0.855, 0.625) < 0.042):
                return _WHITE
            return _GREEN
        # radio emitter: a dot with two arcs radiating up-right
        ox, oy = 0.645, 0.795
        r = math.hypot(x - ox, y - oy)
        if r < 0.042:
            return _WHITE
        ang = math.degrees(math.atan2(-(y - oy), x - ox))
        if 5 <= ang <= 85 and (abs(r - 0.11) < 0.026 or abs(r - 0.185) < 0.026):
            return _WHITE
        return _AMBER
    inside = _inside(x, y, _ARROW)
    dist = _poly_dist(x, y, _ARROW)
    if inside and dist >= stroke:
        return _WHITE
    if inside or dist < stroke:
        return _BLACK
    return None


def render(state: str, size: int) -> bytes:
    """RGBA pixels, row-major, anti-aliased by supersampling."""
    ss = 4 if size <= 64 else 2
    out = bytearray(size * size * 4)
    n = ss * ss
    stroke = max(0.035, 1.1 / size)  # keep the pointer outline visible at 16px
    for py in range(size):
        for px in range(size):
            r = g = b = a = 0
            for sy in range(ss):
                for sx in range(ss):
                    c = _sample((px + (sx + 0.5) / ss) / size, (py + (sy + 0.5) / ss) / size,
                                state, stroke)
                    if c is not None:
                        r += c[0]
                        g += c[1]
                        b += c[2]
                        a += 1
            i = (py * size + px) * 4
            if a:
                out[i:i + 4] = bytes((r // a, g // a, b // a, 255 * a // n))
    return bytes(out)


def png(rgba: bytes, size: int) -> bytes:
    raw = b"".join(b"\x00" + rgba[y * size * 4:(y + 1) * size * 4] for y in range(size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def ico(images: Sequence[Tuple[int, bytes]]) -> bytes:
    """An .ico file holding PNG-compressed images of the given sizes."""
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, data in images:
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        blobs += data
    return header + entries + blobs


def icon_file(cache_dir: Path, state: str, kind: str) -> Path:
    """Path to a cached icon ('png' 256px for macOS, 'ico' for Windows)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{state}-v{ICON_VERSION}.{kind}"
    if not path.exists():
        if kind == "png":
            data = png(render(state, 256), 256)
        else:
            data = ico([(s, png(render(state, s), s)) for s in (16, 20, 24, 32, 40, 48, 64)])
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
    return path


def all_icon_files(cache_dir: Path, kind: str) -> List[Path]:
    return [icon_file(cache_dir, s, kind) for s in STATES]
