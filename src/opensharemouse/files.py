"""Copying files between computers.

When files are copied (Explorer / Finder) on one computer, it *offers* them to
the others: a small "files" message with an id, the top-level names and the
total size.  The receiver pulls the files over a separate encrypted connection
(so a big transfer never delays the mouse), saves them in a temporary folder
and puts them on its own clipboard, ready to paste.

Transfer connection, after the usual handshake (purpose "files"):
    receiver -> {"t": "get", "offer": id}
    sender   -> {"t": "manifest", "entries": [[path, size], ...]}  (size -1 = folder)
                or {"t": "gone"}
    sender   -> the bytes of every file, in manifest order, as raw frames
    sender   -> {"t": "end"}
Paths use "/" and are relative to the offer's top level.

Clipboard images use the same route (an offer of kind "data"): the entries are
then clipboard formats held in memory ("png", "text", "html", "rtf").
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Callable, List, Optional, Tuple

log = logging.getLogger("opensharemouse.files")

CHUNK = 512 * 1024
MAX_ENTRIES = 20000
KEEP_OFFERS = 3                # received offers kept on disk (older ones are deleted)
KEEP_MARK = ".opensharemouse-keep"
MAX_AGE = 24 * 3600            # received files older than this are cleaned up at start

_BAD_WIN = re.compile(r'[<>:"|?*\x00-\x1f]')
_RESERVED_WIN = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                 *(f"LPT{i}" for i in range(1, 10))}

# (relative path, size or -1 for a folder, source path - or the bytes themselves)
Entry = Tuple[str, int, object]
DATA_FORMATS = ("png", "text", "html", "rtf")
MAX_DATA = 256 * 1024 * 1024


class TransferError(Exception):
    pass


class Cancelled(TransferError):
    pass


def default_dir() -> Path:
    return Path(tempfile.gettempdir()) / "OpenShareMouse" / "received"


def build_manifest(paths: List[str], max_bytes: int) -> Tuple[List[Entry], int]:
    """Everything that copying `paths` would copy.  Symbolic links inside
    folders are skipped.  Raises TransferError when it is too much."""
    entries: List[Entry] = []
    total = 0
    used = set()

    def add(rel: str, size: int, src: Optional[str]) -> None:
        nonlocal total
        entries.append((rel, size, src))
        if size > 0:
            total += size
        if len(entries) > MAX_ENTRIES:
            raise TransferError(f"more than {MAX_ENTRIES} files")
        if total > max_bytes:
            raise TransferError(f"more than {human(max_bytes)}")

    for p in paths:
        p = os.path.abspath(p)
        top = os.path.basename(p.rstrip("\\/")) or "item"
        name, n = top, 2
        while name.lower() in used:           # two items with the same name
            stem, ext = os.path.splitext(top)
            name, n = f"{stem} ({n}){ext}", n + 1
        used.add(name.lower())
        if os.path.isdir(p):
            add(name, -1, None)
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(root, d)))
                rel_root = os.path.relpath(root, p)
                base = name if rel_root == "." else name + "/" + rel_root.replace(os.sep, "/")
                for d in dirs:
                    add(base + "/" + d, -1, None)
                for f in sorted(files):
                    full = os.path.join(root, f)
                    if os.path.islink(full) or not os.path.isfile(full):
                        continue
                    add(base + "/" + f, os.path.getsize(full), full)
        elif os.path.isfile(p):
            add(name, os.path.getsize(p), p)
    return entries, total


def safe_relpath(rel: str) -> Path:
    """Turn a path from the other computer into a safe relative path here."""
    if not isinstance(rel, str) or not rel or len(rel) > 4096:
        raise TransferError("bad path")
    parts = []
    for part in rel.split("/"):
        if part in ("", ".", ".."):
            raise TransferError(f"bad path {rel!r}")
        if "\\" in part or "\x00" in part:
            raise TransferError(f"bad path {rel!r}")
        if sys.platform == "win32":
            part = _BAD_WIN.sub("_", part).rstrip(" .") or "_"
            if part.split(".")[0].upper() in _RESERVED_WIN:
                part = "_" + part
        parts.append(part)
    return Path(*parts)


def human(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# ---------------------------------------------------------------------------
# sending side
# ---------------------------------------------------------------------------
def serve(conn, offers: dict) -> None:
    """Answer one request on a transfer connection.  `offers`: id -> entries."""
    req = conn.recv()
    if req.get("t") != "get":
        return
    entries = offers.get(str(req.get("offer")))
    if entries is None:
        conn.send({"t": "gone"})
        return
    conn.send({"t": "manifest", "entries": [[rel, size] for rel, size, _ in entries]})
    for rel, size, src in entries:
        if size < 0:
            continue
        if isinstance(src, (bytes, bytearray)):
            for i in range(0, size, CHUNK):
                conn.send_raw(bytes(src[i:i + CHUNK]))
            continue
        left = size
        with open(src, "rb") as f:
            while left > 0:
                data = f.read(min(CHUNK, left))
                if not data:
                    raise TransferError(f"{rel} got shorter while it was being sent")
                conn.send_raw(data)
                left -= len(data)
    conn.send({"t": "end"})


# ---------------------------------------------------------------------------
# receiving side
# ---------------------------------------------------------------------------
def receive(conn, offer_id: str, dest_root: Path,
            progress: Callable[[int, int], None],
            cancelled: Callable[[], bool]) -> List[str]:
    """Fetch an offer into dest_root/<offer id>/ and return the top-level paths."""
    dest = dest_root / safe_name(offer_id)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    conn.send({"t": "get", "offer": offer_id})
    head = conn.recv()
    if head.get("t") == "gone":
        raise TransferError("the files are no longer on the other computer's clipboard")
    if head.get("t") != "manifest" or not isinstance(head.get("entries"), list):
        raise TransferError("bad reply")
    entries = [(safe_relpath(e[0]), int(e[1])) for e in head["entries"]]
    total = sum(s for _, s in entries if s > 0)
    done = 0
    last_report = 0.0
    tops: List[str] = []
    for rel, size in entries:
        if cancelled():
            raise Cancelled("cancelled")
        target = dest / rel
        if len(rel.parts) == 1:
            tops.append(str(target))
        if size < 0:
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        left = size
        with open(target, "wb") as f:
            while left > 0:
                data = conn.recv_raw()
                if len(data) > left:
                    raise TransferError("more data than announced")
                f.write(data)
                left -= len(data)
                done += len(data)
                now = time.monotonic()
                if now - last_report > 0.2:
                    last_report = now
                    progress(done, total)
                    if cancelled():
                        raise Cancelled("cancelled")
    tail = conn.recv()
    if tail.get("t") != "end":
        raise TransferError("transfer did not finish")
    progress(total, total)
    return tops


def receive_data(conn, offer_id: str, progress: Callable[[int, int], None],
                 cancelled: Callable[[], bool]) -> dict:
    """Fetch a "data" offer (clipboard formats) into memory."""
    conn.send({"t": "get", "offer": offer_id})
    head = conn.recv()
    if head.get("t") == "gone":
        raise TransferError("it is no longer on the other computer's clipboard")
    if head.get("t") != "manifest" or not isinstance(head.get("entries"), list):
        raise TransferError("bad reply")
    entries = [(str(e[0]), int(e[1])) for e in head["entries"]]
    total = sum(s for _, s in entries)
    if any(n not in DATA_FORMATS or s < 0 for n, s in entries) or total > MAX_DATA:
        raise TransferError("bad clipboard data")
    out, done = {}, 0
    for name, size in entries:
        buf = bytearray()
        while len(buf) < size:
            if cancelled():
                raise Cancelled("cancelled")
            buf += conn.recv_raw()
            if len(buf) > size:
                raise TransferError("more data than announced")
        done += size
        progress(done, total)
        out[name] = bytes(buf)
    if conn.recv().get("t") != "end":
        raise TransferError("transfer did not finish")
    return out


def safe_name(offer_id: str) -> str:
    return re.sub(r"[^0-9a-zA-Z]", "", str(offer_id))[:40] or "offer"


def new_offer_id() -> str:
    return uuid.uuid4().hex


def cleanup(dest_root: Path, keep: int = KEEP_OFFERS, max_age: Optional[float] = None) -> None:
    """Delete old received files: all but the newest `keep` offers, and (at
    start) anything older than max_age seconds."""
    try:
        dirs = sorted((d for d in dest_root.iterdir() if d.is_dir()),
                      key=lambda d: d.stat().st_mtime, reverse=True)
    except OSError:
        return
    dirs = [d for d in dirs if not (d / KEEP_MARK).exists()]   # shortcuts point there
    now = time.time()
    for i, d in enumerate(dirs):
        try:
            old = max_age is not None and now - d.stat().st_mtime > max_age
        except OSError:
            continue
        if i >= keep or old:
            shutil.rmtree(d, ignore_errors=True)


def keep(dest_root: Path, offer_id: str) -> None:
    """A shortcut / alias was made to these received files: never clean them up."""
    try:
        (dest_root / safe_name(offer_id) / KEEP_MARK).touch()
    except OSError:
        pass


def describe(names: List[str], count: int, size: int) -> str:
    first = names[0] if names else "files"
    if count <= 1:
        return f"{first} ({human(size)})"
    return f"{first} and {count - 1} more ({human(size)})"
