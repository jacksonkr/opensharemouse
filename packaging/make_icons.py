"""Draw the app icon (pure Python) and write it for packaging:

    python packaging/make_icons.py OUT_DIR

writes OUT_DIR/OpenShareMouse.iconset/ (for `iconutil -c icns` on macOS),
OUT_DIR/OpenShareMouse.ico (Windows), OUT_DIR/OpenShareMouse-1024.png and
OUT_DIR/msix/ (the logos an MSIX package needs).

The design: the status icon's white pointer with a green "connected" badge, on
a blue rounded square laid out on Apple's icon grid (824 of 1024 px).
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from opensharemouse import icons  # noqa: E402

MARGIN = 100 / 1024          # Apple grid: the shape is 824 px of 1024
RADIUS = 185 / 1024
TOP, BOTTOM = (64, 140, 245), (29, 78, 216)     # background gradient
ART = (0.20, 0.17, 0.62)     # where the pointer art goes: x, y, size (unit coords)


def _background(x: float, y: float):
    lo, hi = MARGIN, 1 - MARGIN
    if not (lo <= x <= hi and lo <= y <= hi):
        return None
    # rounded corners
    cx = min(max(x, lo + RADIUS), hi - RADIUS)
    cy = min(max(y, lo + RADIUS), hi - RADIUS)
    if (x - cx) ** 2 + (y - cy) ** 2 > RADIUS ** 2:
        return None
    t = (y - lo) / (hi - lo)
    return tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM))


def sample(x: float, y: float, stroke: float):
    bg = _background(x, y)
    if bg is None:
        return None
    ax, ay, s = ART
    u, v = (x - ax) / s, (y - ay) / s
    if 0 <= u <= 1 and 0 <= v <= 1:
        c = icons._sample(u, v, "connected", stroke)
        if c is not None:
            return c
    return bg


def render(size: int) -> bytes:
    ss = 3 if size <= 128 else 2
    n = ss * ss
    stroke = max(0.03, 1.2 / (size * ART[2]))
    out = bytearray(size * size * 4)
    for py in range(size):
        for px in range(size):
            r = g = b = a = 0
            for sy in range(ss):
                for sx in range(ss):
                    c = sample((px + (sx + 0.5) / ss) / size, (py + (sy + 0.5) / ss) / size,
                               stroke)
                    if c is not None:
                        r, g, b, a = r + c[0], g + c[1], b + c[2], a + 1
            if a:
                i = (py * size + px) * 4
                out[i:i + 4] = bytes((r // a, g // a, b // a, 255 * a // n))
    return bytes(out)


def _png_wide(rgba: bytes, size: int, width: int) -> bytes:
    """`size`-square art centred on a transparent `width` x `size` canvas."""
    pad = (width - size) // 2
    rows = []
    for y in range(size):
        line = rgba[y * size * 4:(y + 1) * size * 4]
        rows.append(b"\x00" + bytes(pad * 4) + line + bytes((width - size - pad) * 4))
    raw = b"".join(rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def msix_assets(out: Path) -> None:
    """Logos named as packaging/AppxManifest.xml refers to them."""
    out.mkdir(parents=True, exist_ok=True)
    for name, size in (("Square44x44Logo", 44), ("Square150x150Logo", 150), ("StoreLogo", 50),
                       ("Square44x44Logo.targetsize-16", 16), ("Square44x44Logo.targetsize-24", 24),
                       ("Square44x44Logo.targetsize-32", 32), ("Square44x44Logo.targetsize-48", 48),
                       ("Square44x44Logo.targetsize-256", 256)):
        (out / f"{name}.png").write_bytes(icons.png(render(size), size))
    (out / "Wide310x150Logo.png").write_bytes(_png_wide(render(150), 150, 310))


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    pngs = {}
    for size in (16, 32, 48, 64, 128, 256, 512, 1024):
        print(f"drawing {size}px...", flush=True)
        pngs[size] = icons.png(render(size), size)
    iconset = out / "OpenShareMouse.iconset"
    iconset.mkdir(exist_ok=True)
    for base in (16, 32, 128, 256, 512):
        (iconset / f"icon_{base}x{base}.png").write_bytes(pngs[base])
        (iconset / f"icon_{base}x{base}@2x.png").write_bytes(pngs[base * 2])
    (out / "OpenShareMouse.ico").write_bytes(
        icons.ico([(s, pngs[s]) for s in (16, 32, 48, 64, 128, 256)]))
    (out / "OpenShareMouse-1024.png").write_bytes(pngs[1024])
    msix_assets(out / "msix")
    print("wrote", out)


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "build/icons"))
