"""Clipboard images travel between computers as PNG.

Windows apps often put only a device-independent bitmap (CF_DIB) on the
clipboard; this turns one into a PNG without any third-party library.  (The
other direction, PNG -> bitmap, uses the operating system: GDI+ on Windows,
AppKit on macOS.)
"""

from __future__ import annotations

import struct
import zlib
from typing import Optional

BI_RGB, BI_BITFIELDS = 0, 3


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def encode_png(width: int, height: int, rows, rgba: bool) -> bytes:
    """rows: top-to-bottom sequence of raw RGB(A) row bytes."""
    raw = b"".join(b"\x00" + bytes(r) for r in rows)    # filter type 0 on every row
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6 if rgba else 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(raw, 3)) + _chunk(b"IEND", b""))


def png_size(data: bytes) -> Optional[tuple]:
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n") or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def dib_to_png(dib: bytes) -> Optional[bytes]:
    """A CF_DIB / CF_DIBV5 block (header + pixels) as PNG, or None if the
    format isn't one we handle (24/32-bit uncompressed, the common case)."""
    if len(dib) < 40:
        return None
    (hsize, width, height, _planes, bpp, comp) = struct.unpack_from("<IiiHHI", dib, 0)
    if width <= 0 or height == 0 or bpp not in (24, 32) or comp not in (BI_RGB, BI_BITFIELDS):
        return None
    offset = hsize
    if comp == BI_BITFIELDS:
        if hsize == 40:
            masks = struct.unpack_from("<III", dib, 40)
            offset += 12
        else:
            masks = struct.unpack_from("<III", dib, 40)  # inside a V4/V5 header
        if bpp != 32 or masks != (0x00FF0000, 0x0000FF00, 0x000000FF):
            return None
    clr_used = struct.unpack_from("<I", dib, 32)[0]
    offset += 4 * clr_used
    bottom_up = height > 0
    height = abs(height)
    stride = ((width * bpp + 31) // 32) * 4
    if len(dib) < offset + stride * height:
        return None
    px = memoryview(dib)[offset:offset + stride * height]
    n = width * (bpp // 8)
    order = range(height - 1, -1, -1) if bottom_up else range(height)

    if bpp == 24:
        rows = []
        for y in order:
            src = px[y * stride:y * stride + n]
            row = bytearray(n)
            row[0::3], row[1::3], row[2::3] = src[2::3], src[1::3], src[0::3]
            rows.append(row)
        return encode_png(width, height, rows, rgba=False)

    # 32 bit: BGRA, though many programs leave the alpha byte at 0
    rows = []
    for y in order:
        src = px[y * stride:y * stride + n]
        row = bytearray(n)
        row[0::4], row[1::4], row[2::4], row[3::4] = src[2::4], src[1::4], src[0::4], src[3::4]
        rows.append(row)
    if not any(any(r[3::4]) for r in rows):
        for r in rows:            # no alpha at all: the image is opaque
            r[3::4] = b"\xff" * width
    return encode_png(width, height, rows, rgba=True)
