"""The heart of OpenShareMouse: connections, screen switching and forwarding.

Every machine runs the same Node.  Roles are per-moment, not per-machine:

* LOCAL        - the pointer is on this machine and nothing is forwarded.
* CONTROLLING  - our physical mouse/keyboard drive another machine (target).
                 Local input is swallowed and sent over the network.
* CONTROLLED   - another machine (controller) drives us; we inject what it sends.

Where the pointer may cross is decided by the shared layout (see layout.py):
every machine knows every machine's monitors and where they sit on a common
canvas.  The machine being controlled owns its own pointer: the controller only
sends relative movement, and the target decides when the pointer walks off one
of its edges - back to the controller, or on to a third machine.  A lost
connection can never leave a pointer stuck: the controller simply takes its
pointer back.

Messages (dicts with "t"):
  controller -> target : enter{x,y,drag?} exit m{x,y} b{b,d} w{x,y} k{k,d}
  target -> controller : leave{to,x,y,drag?}  release
  (drag: files being dragged across the edge - an offer, see files.py)
  either way           : screens{rects} layout{layout} clip{text} ping locked{v}
                         files{id,names,count,size,port}  (an offer; see files.py)
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import queue
import random
import socket
import sys
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import files as fx
from . import geometry
from . import layout as lay
from . import wake
from .config import Config
from .crypto import AuthError, derive_psk, group_tag
from .discovery import Discovery
from .geometry import Rect
from .keymap import MODIFIERS, generic, translate_modifier
from .locate import Gestures
from .platform.base import Backend
from .protocol import Connection, ProtocolError

log = logging.getLogger("opensharemouse")

TAKEOVER_PX = 3          # local mouse movement that takes control back
PING_INTERVAL = 1.0
SCREEN_REFRESH = 2.0
CLIPBOARD_POLL = 0.3
DOUBLE_PRESS = 0.5       # seconds between the two presses of the panic key
RESUME_WAIT = 10.0       # a computer that drops off this briefly (a restart) gets the pointer back
RESUME_MOVED = 40        # ...unless this computer's own mouse was used meanwhile (pixels)
DRAG_HOLD = 0.4          # longest the pointer is held while a drag starts
WAKE_GAP = 5.0           # a heartbeat this late means the computer was asleep
ACTIVITY_EVERY = 15.0    # how often to tell the OS "the user is active" while sharing
WOL_EVERY = 10.0         # at most one Wake-on-LAN packet per computer this often

SETTINGS_LIVE = {  # settings the UI may change, applied immediately
    "clipboard": bool, "mouse_speed": float,
    "scroll_speed": float, "invert_scroll": bool, "hide_cursor": bool,
    "prevent_corners": bool, "corner_size": int, "switch_modifier": str,
    "panic_key": str, "panic_double_press": bool, "auto_restart_on_update": bool,
    "highlight_pointer": bool, "highlight_shake": bool, "highlight_ctrl": bool,
    "highlight_esc": bool, "share_files": bool, "files_max_mb": int, "files_prefetch_mb": int,
    "keep_awake": bool, "wake_on_lan": bool, "drag_drop": bool,
}
SETTINGS_RESTART = {  # need a restart to take effect
    "name": str, "password": str, "port": int, "discovery": bool, "ui_port": int,
}
SHORTCUT_STYLES = ("system", "windows", "macos")
# shared pointer options, stored in the synced layout document (all off by default)
EDGE_OPTIONS = ("jump_gaps", "wrap_x", "wrap_y")
TRAIL = 4                # recent moves used for the direction of travel


def _clip_key(fmts: dict) -> str:
    h = hashlib.sha1()
    for k in sorted(fmts):
        v = fmts[k]
        h.update(k.encode() + b"\0" + (v if isinstance(v, bytes) else v.encode("utf-8")) + b"\0")
    return h.hexdigest()


def _clip_desc(fmts: dict) -> str:
    parts = []
    if fmts.get("png"):
        parts.append(f"image, {fx.human(len(fmts['png']))}")
    if fmts.get("text"):
        parts.append(f"{len(fmts['text'])} chars")
    if fmts.get("html") or fmts.get("rtf"):
        parts.append("formatted")
    return ", ".join(parts) or "empty"


def _names(paths: List[str]) -> str:
    first = Path(paths[0]).name
    return first if len(paths) == 1 else f"{first} and {len(paths) - 1} more"


def _offer_desc(offer: dict) -> str:
    if offer.get("kind") == "data":
        return f"an image ({fx.human(offer['size'])})"
    return fx.describe(offer["names"], offer["count"], offer["size"])


class PortInUse(RuntimeError):
    """Our TCP port is taken - usually another copy of OpenShareMouse."""


class Mode(Enum):
    LOCAL = "local"
    CONTROLLING = "controlling"
    CONTROLLED = "controlled"


def _parse_combo(spec: str) -> frozenset:
    return frozenset(generic(p.strip().lower()) for p in spec.split("+") if p.strip())


def _rects(raw) -> List[Rect]:
    return [Rect(*map(float, r[:4])) for r in raw or [] if len(r) >= 4 and r[2] > 0 and r[3] > 0]


class Node:
    def __init__(self, cfg: Config, backend: Backend, *, enable_discovery: Optional[bool] = None,
                 save_config: Optional[Callable[[], None]] = None,
                 files_dir: Optional[Path] = None):
        self.cfg = cfg
        self.id = cfg.id
        self.backend = backend
        self.psk = derive_psk(cfg.password)
        self.group = group_tag(self.psk)
        self.os_name = backend.os_name
        self._discovery_enabled = cfg.discovery if enable_discovery is None else enable_discovery
        self._save_config = save_config or (lambda: None)

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list = []
        self._listen_sock: Optional[socket.socket] = None
        self.listen_port: int = cfg.port
        self.started_at = time.time()

        # connections
        self.conns: Dict[str, Connection] = {}
        self._host_peer: Dict[str, str] = {}             # dial target -> peer id
        self._dialing: set = set()
        self._next_dial: Dict[str, float] = {}
        self._dial_backoff: Dict[str, float] = {}
        self._discovered: Dict[str, tuple] = {}          # id -> ip,port,name,seen
        self.discovery: Optional[Discovery] = None

        # layout: every known machine's monitors + where they sit on the canvas
        self.screens = list(backend.screens())
        self.machine_screens: Dict[str, List[Rect]] = {}
        self.machine_meta: Dict[str, dict] = {}
        for mid, info in (cfg.machines or {}).items():
            if mid != self.id and isinstance(info, dict):
                self.machine_screens[mid] = _rects(info.get("screens"))
                self.machine_meta[mid] = {"name": str(info.get("name", "?")),
                                          "os": str(info.get("os", "")),
                                          "mac": info.get("mac"), "ip": info.get("ip")}
        self.machine_screens[self.id] = self.screens
        self.machine_meta[self.id] = {"name": cfg.name, "os": self.os_name}
        if not lay.is_valid(cfg.layout):
            cfg.layout = lay.empty_layout()
        self.world = lay.World({}, {})        # machines online now
        self.world_all = lay.World({}, {})    # ...and the ones asleep or away

        # outgoing work: ("send", peer_id, msg) | ("call", fn)
        self._out: "queue.SimpleQueue[tuple]" = queue.SimpleQueue()
        # clipboard contents to apply here:
        #   ("formats", {"text", "html", "rtf", "png"}, offer id or None) | ("files", [paths], offer id)
        self._clip_in: "queue.SimpleQueue[tuple]" = queue.SimpleQueue()

        # file copy: offers we made (id -> manifest) and the latest one made to us
        self.files_dir = files_dir or fx.default_dir()
        self._offers: Dict[str, list] = {}
        self._drag_offers: set = set()        # offers that left here by dragging
        self._incoming: Optional[dict] = None
        self._fetching: Optional[dict] = None      # the offer being downloaded
        self.transfer: Optional[dict] = None       # progress, for the UI and tray

        # state machine
        self.mode = Mode.LOCAL
        self.target: Optional[str] = None
        self.controller: Optional[str] = None

        # controller-side bookkeeping (hook thread)
        self._buttons_down: set = set()       # physical buttons held locally
        self._key_dest: Dict[str, str] = {}   # key name -> "local" | "remote"
        self._held: set = set()               # physical keys held
        self._panic_last = 0.0
        self._exit_point = (0.0, 0.0)
        self._exit_side = "right"

        # target-side bookkeeping
        self._vpos = (0.0, 0.0)
        self._injected_keys: set = set()
        self._injected_raw: set = set()      # the same keys, as the controller named them
        self._injected_buttons: set = set()
        self._controller_os = ""
        self._rtt: dict = {}           # peer id -> last round trip (ms)
        self._slow_logged = 0.0
        self._enter_t = 0.0            # when the pointer last arrived here
        self._trail: list = []         # recent local positions (direction of travel)
        self._ctrail: list = []        # recent injected deltas while controlled
        self._gestures = Gestures(self._gesture_enabled)
        self.restart_pending = False   # a saved setting only takes effect after a restart
        self._last_xy: Optional[tuple] = None
        self.locked = False            # this computer's screen is locked
        self._peer_locked: set = set() # others whose lock screen can't be used remotely
        self._last_active = 0.0        # last "user is active" sent to the OS
        self._awake = False            # keeping the computer from idle sleep
        self._wake_check = 0.0
        self._woken: Dict[str, float] = {}
        self._media_seen: set = set()
        # dragging files across: buttons physically held here (whatever the mode),
        # where the left button went down while controlled, the drag arriving here
        self._phys_buttons: set = set()
        self._drag_origin: Optional[tuple] = None
        self._drag_in: Optional[dict] = None
        self._drag_busy = False
        self._drag_start_at: Optional[tuple] = None
        # the computer we were controlling dropped off (restarting?): wait for it
        self._resume: Optional[dict] = None
        self._drag_hold = 0.0       # until then the pointer stays put: a drag is starting

        # observers (used by tests / future UI)
        self.on_state_change: Optional[Callable[[Mode], None]] = None

        with self._lock:
            self._ensure_placed(broadcast=False)
            self._rebuild_world()

    # =====================================================================
    # lifecycle
    # =====================================================================
    def start(self) -> None:
        self._listen_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self._listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self._listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        deadline = time.monotonic() + 5  # after a restart the old process may still be exiting
        while True:
            try:
                self._listen_sock.bind(("0.0.0.0", self.cfg.port))
                break
            except OSError as e:
                if time.monotonic() > deadline:
                    self._listen_sock.close()
                    raise PortInUse(f"Cannot listen on TCP port {self.cfg.port}: {e}") from e
                time.sleep(0.25)
        self._listen_sock.listen(8)
        self.listen_port = self._listen_sock.getsockname()[1]

        self.backend.start(self)
        fx.cleanup(self.files_dir, max_age=fx.MAX_AGE)

        for target, name in ((self._accept_loop, "accept"), (self._dial_loop, "dial"),
                             (self._sender_loop, "sender"), (self._heartbeat_loop, "heartbeat"),
                             (self._clipboard_loop, "clipboard")):
            t = threading.Thread(target=target, name=f"osm-{name}", daemon=True)
            t.start()
            self._threads.append(t)

        if self._discovery_enabled:
            self.discovery = Discovery(self.id, self.cfg.name, self.listen_port,
                                       self.group, self._on_discovered)
            self.discovery.start()

        log.info("%s ready on port %d (id %s, %s)", self.cfg.name, self.listen_port,
                 self.id[:8], self.os_name)

    def stop(self, resume_file: Optional[Path] = None) -> None:
        """Shut down.  With resume_file (a restart), note who had the pointer,
        so the restarted program can give it back."""
        if self._stop.is_set():
            return
        self._stop.set()
        with self._lock:
            if self.mode == Mode.CONTROLLING:
                target, point, side = self.target, self._exit_point, self._exit_side
                self._go_home(center=True, notify=False)
                if resume_file and target:
                    try:
                        resume_file.write_text(json.dumps({
                            "target": target, "exit": list(point), "side": side,
                            "cursor": list(self.backend.cursor_pos()), "at": time.time()}))
                    except (OSError, TypeError):
                        log.exception("saving where the pointer was")
            elif self.mode == Mode.CONTROLLED:
                self._release_injected()
        if self.discovery:
            self.discovery.stop()
        try:
            self.backend.set_cursor_hidden(False)
        except Exception:
            log.exception("restoring cursor")
        self.backend.stop()
        if self._listen_sock:
            try:
                self._listen_sock.close()
            except OSError:
                pass
        for c in list(self.conns.values()):
            c.close()

    def _set_mode(self, mode: Mode) -> None:
        self.mode = mode
        if self.on_state_change:
            try:
                self.on_state_change(mode)
            except Exception:
                log.exception("state observer")

    # =====================================================================
    # connection management
    # =====================================================================
    def _accept_loop(self) -> None:
        assert self._listen_sock
        while not self._stop.is_set():
            try:
                sock, addr = self._listen_sock.accept()
            except OSError:
                if self._stop.is_set():
                    return
                time.sleep(0.2)
                continue
            threading.Thread(target=self._handshake, args=(sock, False, addr[0], None),
                             daemon=True, name="osm-handshake").start()

    def _dial_targets(self) -> list:
        """(key, host, port, delay) for every peer we should try to reach."""
        out = []
        for entry in self.cfg.peers:
            entry = entry.strip()
            if not entry:
                continue
            host, _, port = entry.rpartition(":")
            if not host or not port.isdigit():
                host, port = entry, str(self.cfg.port)
            out.append((f"{host}:{port}", host, int(port), 0.0))
        now = time.monotonic()
        for pid, (ip, port, _name, seen) in list(self._discovered.items()):
            if now - seen > 10:
                continue
            # Both sides dial; the higher id waits a bit so usually only one link forms.
            delay = 0.0 if self.id < pid else 3.0
            out.append((f"id:{pid}", ip, port, delay))
        return out

    def _dial_loop(self) -> None:
        first_seen: Dict[str, float] = {}
        while not self._stop.wait(0.5):
            now = time.monotonic()
            for key, host, port, delay in self._dial_targets():
                pid = key[3:] if key.startswith("id:") else self._host_peer.get(key)
                if pid and pid in self.conns:
                    first_seen.pop(key, None)
                    continue
                if key in self._dialing or now < self._next_dial.get(key, 0):
                    continue
                if delay:
                    t0 = first_seen.setdefault(key, now)
                    if now - t0 < delay:
                        continue
                self._dialing.add(key)
                threading.Thread(target=self._dial, args=(key, host, port), daemon=True,
                                 name="osm-dial").start()

    def _dial(self, key: str, host: str, port: int) -> None:
        try:
            sock = socket.create_connection((host, port), timeout=3)
        except OSError as e:
            self._dial_failed(key, f"cannot reach {host}:{port} ({e.strerror or e})")
            return
        ok = self._handshake(sock, True, host, key)
        if not ok:
            self._dial_failed(key, None)
        else:
            self._dial_backoff.pop(key, None)
            self._dialing.discard(key)

    def _dial_failed(self, key: str, why: Optional[str]) -> None:
        backoff = min(self._dial_backoff.get(key, 0.5) * 2, 10.0)
        self._dial_backoff[key] = backoff
        self._next_dial[key] = time.monotonic() + backoff * random.uniform(0.8, 1.2)
        self._dialing.discard(key)
        if why:
            lvl = logging.INFO if backoff >= 8 else logging.DEBUG
            log.log(lvl, "%s; retrying", why)

    def _handshake(self, sock: socket.socket, initiator: bool, addr: str, dial_key: Optional[str]) -> bool:
        try:
            conn = Connection.establish(sock, initiator=initiator, my_id=self.id,
                                        my_name=self.cfg.name, my_os=self.os_name,
                                        psk=self.psk, address=addr)
        except AuthError as e:
            log.warning("%s: %s", addr, e)
            sock.close()
            return False
        except (OSError, ProtocolError, ValueError, KeyError) as e:
            log.debug("handshake with %s failed: %s", addr, e)
            sock.close()
            return False
        if conn.peer.purpose == "files":
            self._serve_files(conn)
            return True
        if dial_key:
            self._host_peer[dial_key] = conn.peer.id
        self._register(conn)
        return True

    def _register(self, conn: Connection) -> None:
        pid = conn.peer.id
        with self._lock:
            existing = self.conns.get(pid)
            if existing and not existing.closed:
                lower = min(self.id, pid)
                if existing.initiator_id != conn.initiator_id and existing.initiator_id == lower:
                    # Both sides keep the link started by the lower id.
                    conn.close()
                    return
                self.conns[pid] = conn
                existing.close()
            else:
                self.conns[pid] = conn
                log.info("Connected to %s (%s) at %s", conn.peer.name, conn.peer.os, conn.address)
            meta = self.machine_meta.setdefault(pid, {})
            meta.update(name=conn.peer.name, os=conn.peer.os)
            self._rebuild_world()
        threading.Thread(target=self._recv_loop, args=(conn,), daemon=True, name="osm-recv").start()
        threading.Thread(target=self._learn_mac, args=(pid, conn), daemon=True,
                         name="osm-arp").start()
        self._send(pid, {"t": "screens", "rects": [list(r) for r in self.screens]})
        self._send(pid, {"t": "layout", "layout": self.cfg.layout})
        if self.locked:
            self._send(pid, {"t": "locked", "v": True,
                             "usable": self.backend.injects_when_locked})
        self._maybe_resume(pid)

    def _recv_loop(self, conn: Connection) -> None:
        reason = "closed"
        try:
            while not self._stop.is_set():
                msg = conn.recv()
                try:
                    self._handle(conn.peer.id, msg)
                except Exception:
                    log.exception("error handling %r", msg.get("t"))
        except socket.timeout:
            reason = "no response (timed out)"
        except AuthError:
            reason = "corrupted or forged data"
        except (OSError, ConnectionError, ProtocolError, ValueError) as e:
            reason = str(e) or e.__class__.__name__
        finally:
            conn.close()
            self._on_conn_closed(conn, reason)

    def _resume_expired(self, pid: str) -> None:
        with self._lock:
            r = self._resume
            if not r or r["target"] != pid or time.monotonic() < r["until"] - 0.05:
                return
            self._resume = None
            if self.mode == Mode.CONTROLLING and self.target == pid and pid not in self.conns:
                log.info("Pointer returned to this computer")
                self._go_home(center=False, notify=False)

    def resume_after_restart(self, path: Path) -> None:
        """We were restarted while controlling another computer: give it the
        pointer back once it reconnects (if this mouse isn't being used here)."""
        try:
            data = json.loads(path.read_text())
            path.unlink()
        except (OSError, ValueError):
            return
        try:
            if time.time() - float(data["at"]) > 60:
                return
            cx, cy = self.backend.cursor_pos()
            ox, oy = data["cursor"]
            if abs(cx - ox) + abs(cy - oy) > RESUME_MOVED:
                return                      # someone is using this computer's mouse
            self._resume = {"target": str(data["target"]), "until": time.monotonic() + RESUME_WAIT,
                            "exit": (float(data["exit"][0]), float(data["exit"][1])),
                            "side": str(data["side"]), "cursor": (ox, oy)}
        except (KeyError, TypeError, ValueError):
            return
        log.info("Giving the pointer back to %s once it reconnects",
                 self.machine_meta.get(self._resume["target"], {}).get("name", "the other computer"))
        t = threading.Timer(RESUME_WAIT, lambda: setattr(self, "_resume", None)
                            if self._resume and time.monotonic() >= self._resume["until"] - 0.05
                            else None)
        t.daemon = True
        t.start()

    def _maybe_resume(self, pid: str) -> None:
        """`pid` (re)connected: was it holding the pointer when the link dropped?"""
        with self._lock:
            r = self._resume
            if not r or r["target"] != pid or time.monotonic() > r["until"]:
                return
            self._resume = None
            if self.mode == Mode.CONTROLLING and self.target == pid:
                pass                        # it restarted; we kept the pointer for it
            elif self.mode == Mode.LOCAL and "exit" in r:
                cx, cy = self.backend.cursor_pos()
                ox, oy = r["cursor"]
                if abs(cx - ox) + abs(cy - oy) > RESUME_MOVED:
                    return                  # this computer's mouse was used meanwhile
                self._exit_point = r["exit"]
                self._exit_side = r["side"]
                self.target = pid
                self._set_mode(Mode.CONTROLLING)
                self.backend.begin_capture()
                if self.cfg.hide_cursor:
                    self._call_later(lambda: self.backend.set_cursor_hidden(True)
                                     if self.mode == Mode.CONTROLLING else None)
            else:
                return
        self._send(pid, {"t": "enter", "x": 0, "y": 0, "keep": True})
        c = self.conns.get(pid)
        log.info("Pointer back on %s", c.peer.name if c else pid)

    def _on_conn_closed(self, conn: Connection, reason: str) -> None:
        pid = conn.peer.id
        with self._lock:
            if self.conns.get(pid) is not conn:
                return  # a replaced duplicate link; the peer is still connected
            del self.conns[pid]
            self._peer_locked.discard(pid)
            self._rebuild_world()
            if not self._stop.is_set():
                log.warning("Disconnected from %s: %s", conn.peer.name, reason)
            if self.mode == Mode.CONTROLLING and self.target == pid:
                if self._stop.is_set():
                    self._go_home(center=False, notify=False)
                else:
                    # probably restarting (an update): hold the pointer for it
                    log.info("Waiting a moment for %s to come back", conn.peer.name)
                    self._resume = {"target": pid, "until": time.monotonic() + RESUME_WAIT}
                    t = threading.Timer(RESUME_WAIT, self._resume_expired, args=(pid,))
                    t.daemon = True
                    t.start()
            elif self.mode == Mode.CONTROLLED and self.controller == pid:
                self._release_injected()
                self.controller = None
                self._set_mode(Mode.LOCAL)
        for key, p in list(self._host_peer.items()):
            if p == pid:
                self._next_dial[key] = 0
        self._dial_backoff.clear()

    def _on_discovered(self, pid: str, name: str, ip: str, port: int) -> None:
        if pid not in self._discovered and pid not in self.conns:
            log.info("Found %s at %s", name, ip)
        self._discovered[pid] = (ip, port, name, time.monotonic())

    # =====================================================================
    # layout
    # =====================================================================
    def _rebuild_world(self) -> None:
        """Recompute global geometry for the machines reachable right now.
        Caller holds the lock."""
        online = {self.id} | set(self.conns)
        machines = {m: s for m, s in self.machine_screens.items() if m in online and s}
        self.world = lay.World(machines, self.cfg.layout["pos"])
        everyone = {m: s for m, s in self.machine_screens.items() if s}
        self.world_all = lay.World(everyone, self.cfg.layout["pos"])

    def _ensure_placed(self, broadcast: bool = True) -> None:
        """Give newly seen machines a default spot. Caller holds the lock."""
        order = [self.id] + sorted(m for m in self.machine_screens if m != self.id)
        candidate = copy.deepcopy(self.cfg.layout)
        if lay.place_missing(candidate, self.machine_screens, order):
            candidate["version"] = candidate.get("version", 0) + 1
            candidate["by"] = self.id
            self._adopt_layout(candidate, broadcast=broadcast)

    def _adopt_layout(self, new: dict, broadcast: bool) -> None:
        """Caller holds the lock."""
        self.cfg.layout = new
        self._rebuild_world()
        self._persist()
        if broadcast:
            self._broadcast({"t": "layout", "layout": new})

    def _persist(self) -> None:
        self.cfg.machines = {
            mid: {"name": self.machine_meta.get(mid, {}).get("name", "?"),
                  "os": self.machine_meta.get(mid, {}).get("os", ""),
                  "mac": self.machine_meta.get(mid, {}).get("mac"),
                  "ip": self.machine_meta.get(mid, {}).get("ip"),
                  "screens": [list(r) for r in s]}
            for mid, s in self.machine_screens.items() if mid != self.id
        }
        try:
            self._save_config()
        except Exception:
            log.exception("saving settings")

    def _on_peer_screens(self, pid: str, rects: List[Rect]) -> None:
        with self._lock:
            if rects == self.machine_screens.get(pid):
                return
            self.machine_screens[pid] = rects
            self._ensure_placed()
            self._rebuild_world()
            self._persist()

    def _on_peer_layout(self, new: dict) -> None:
        if not lay.is_valid(new):
            return
        with self._lock:
            if lay.newer(new, self.cfg.layout):
                log.info("Display layout %r updated", new.get("name", ""))
                self._adopt_layout(new, broadcast=False)
                self._ensure_placed()

    def set_layout(self, name: str, pos: Dict[str, list]) -> dict:
        """Save a layout edited by the user and share it with everyone."""
        with self._lock:
            new = copy.deepcopy(self.cfg.layout)
            new["name"] = str(name)[:80] or "My layout"
            for mid, p in pos.items():
                if mid in self.machine_screens and isinstance(p, (list, tuple)) and len(p) == 2:
                    new["pos"][mid] = [round(float(p[0])), round(float(p[1]))]
            new["version"] = new.get("version", 0) + 1
            new["by"] = self.id
            self._adopt_layout(new, broadcast=True)
            return new

    def forget_machine(self, mid: str) -> None:
        with self._lock:
            if mid == self.id or mid in self.conns:
                return
            self.machine_screens.pop(mid, None)
            self.machine_meta.pop(mid, None)
            new = copy.deepcopy(self.cfg.layout)
            new["pos"].pop(mid, None)
            new["version"] = new.get("version", 0) + 1
            new["by"] = self.id
            self._adopt_layout(new, broadcast=True)

    # =====================================================================
    # outgoing
    # =====================================================================
    def _send(self, pid: str, msg: dict) -> None:
        self._out.put(("send", pid, msg))

    def _broadcast(self, msg: dict) -> None:
        for pid in list(self.conns):
            self._send(pid, msg)

    def _call_later(self, fn: Callable[[], None]) -> None:
        self._out.put(("call", fn))

    def _sender_loop(self) -> None:
        while not self._stop.is_set():
            try:
                batch = [self._out.get(timeout=0.5)]
            except queue.Empty:
                continue
            while True:
                try:
                    batch.append(self._out.get_nowait())
                except queue.Empty:
                    break
            for item in self._coalesce(batch):
                if item[0] == "call":
                    try:
                        item[1]()
                    except Exception:
                        log.exception("deferred call failed")
                    continue
                _, pid, msg = item
                conn = self.conns.get(pid)
                if not conn:
                    continue
                try:
                    conn.send(msg)
                except (OSError, ConnectionError):
                    conn.close()  # the recv loop reports the disconnect

    @staticmethod
    def _coalesce(batch: list) -> list:
        """Merge runs of mouse-move messages to the same peer into one."""
        out: list = []
        for item in batch:
            if (item[0] == "send" and item[2].get("t") == "m" and out and out[-1][0] == "send"
                    and out[-1][1] == item[1] and out[-1][2].get("t") == "m"):
                prev = out[-1][2]
                out[-1] = ("send", item[1], {"t": "m", "x": prev["x"] + item[2]["x"],
                                             "y": prev["y"] + item[2]["y"]})
            else:
                out.append(item)
        return out

    def _heartbeat_loop(self) -> None:
        last_screens = 0.0
        last_beat = time.time()
        while not self._stop.wait(PING_INTERVAL):
            now_wall = time.time()
            if now_wall - last_beat > PING_INTERVAL + WAKE_GAP:
                self._on_wake(now_wall - last_beat)
            last_beat = now_wall
            self._check_locked()
            self._update_keep_awake()
            for pid in list(self.conns):
                self._send(pid, {"t": "ping", "ts": time.monotonic()})
            try:
                self.backend.health_check()
            except Exception:
                log.exception("health check")
            now = time.monotonic()
            if now - last_screens >= SCREEN_REFRESH:
                last_screens = now
                try:
                    s = list(self.backend.screens())
                    if s and s != self.screens:
                        log.info("This computer's displays changed: %s", s)
                        with self._lock:
                            self.screens = s
                            self.machine_screens[self.id] = s
                            self._rebuild_world()
                        self._broadcast({"t": "screens", "rects": [list(r) for r in s]})
                except Exception:
                    log.exception("reading screen layout")

    def _on_wake(self, slept: float) -> None:
        """The computer slept (or the process was frozen): links are probably
        dead; drop them now and reconnect at once instead of waiting."""
        log.info("Woke up after %.0f s; reconnecting", slept)
        for c in list(self.conns.values()):
            c.close()
        self._next_dial.clear()
        self._dial_backoff.clear()

    def _check_locked(self) -> None:
        try:
            locked = bool(self.backend.screen_locked())
        except Exception:
            log.exception("checking the lock screen")
            return
        if locked == self.locked:
            return
        self.locked = locked
        usable = self.backend.injects_when_locked
        log.info("Screen %s", "locked" if locked else "unlocked")
        self._broadcast({"t": "locked", "v": locked, "usable": usable})
        if not locked:
            return
        with self._lock:
            if self.mode == Mode.CONTROLLING:
                # our own keyboard and mouse now belong to our lock screen
                self._go_home(center=False, notify=True)
                return
        if not usable:
            self._take_back()   # input can't reach this lock screen: hand the pointer back

    def _update_keep_awake(self) -> None:
        """While connected, don't let the computer fall asleep by itself (the
        display may still turn off; the shared mouse turns it back on)."""
        want = bool(self.cfg.keep_awake and self.conns)
        if want == self._awake:
            return
        try:
            self.backend.keep_awake(want)
            self._awake = want
            log.info("Idle sleep %s", "prevented while connected" if want else "allowed again")
        except Exception:
            log.exception("changing sleep settings")

    def _active(self, force: bool = False) -> None:
        """Input is being shared: tell the OS the user is active, so this
        computer's display wakes up / doesn't sleep or lock meanwhile."""
        now = time.monotonic()
        if force or now - self._last_active >= ACTIVITY_EVERY:
            self._last_active = now
            self._call_later(self._declare_active)

    def _declare_active(self) -> None:
        try:
            self.backend.user_active()
        except Exception:
            log.exception("waking the display")

    # -- Wake-on-LAN ----------------------------------------------------------------
    def _learn_mac(self, pid: str, conn: Connection) -> None:
        try:
            ip = conn.sock.getpeername()[0]
        except OSError:
            return
        mac = wake.mac_for_ip(ip)
        with self._lock:
            meta = self.machine_meta.setdefault(pid, {})
            if mac and (meta.get("mac"), meta.get("ip")) != (mac, ip):
                meta.update(mac=mac, ip=ip)
                log.debug("%s has network address %s", meta.get("name"), mac)
                self._persist()

    def _wake_toward(self, x: float, y: float, side: str, direction, opts: dict) -> None:
        """The pointer pushes against an edge with nothing online beyond it:
        if a sleeping computer sits there in the layout, wake it up."""
        now = time.monotonic()
        if not self.cfg.wake_on_lan or now - self._wake_check < 1.0:
            return
        self._wake_check = now
        world = self.world_all
        if self.id not in world.machines:
            return
        hit = world.find_target(self.id, x, y, side, direction, inset=1, **opts)
        if hit and hit[0] != self.id and hit[0] not in self.conns:
            mid = hit[0]
            if now - self._woken.get(mid, -WOL_EVERY) >= WOL_EVERY:
                self._woken[mid] = now
                self._call_later(lambda: self._wake(mid))

    def _wake(self, mid: str) -> None:
        meta = self.machine_meta.get(mid, {})
        if not meta.get("mac"):
            log.info("%s is asleep or away (its network address is unknown, can't wake it)",
                     meta.get("name", mid))
            return
        log.info("Waking %s (Wake-on-LAN to %s)", meta.get("name", mid), meta["mac"])
        try:
            wake.send_magic(meta["mac"], meta.get("ip"))
        except (OSError, ValueError) as e:
            log.warning("Wake-on-LAN failed: %s", e)

    # =====================================================================
    # clipboard
    # =====================================================================
    def _clipboard_loop(self) -> None:
        b = self.backend
        try:
            last_seq = b.clipboard_seq()
        except Exception:
            log.exception("clipboard unavailable; clipboard sharing disabled")
            return
        last_key: Optional[str] = None
        last_files: Optional[tuple] = None
        while not self._stop.wait(CLIPBOARD_POLL):
            try:
                while True:
                    try:
                        item = self._clip_in.get_nowait()
                    except queue.Empty:
                        break
                    if item[2] and (self._incoming is None or self._incoming["id"] != item[2]):
                        continue   # something newer was copied meanwhile
                    if item[0] == "formats":
                        fmts = item[1]
                        if set(fmts) - {"text"}:
                            b.set_clipboard_formats(fmts)
                        else:
                            b.set_clipboard_text(fmts.get("text") or "")
                        last_key, last_files = _clip_key(fmts), None
                        log.info("Clipboard received (%s)", _clip_desc(fmts))
                    else:
                        b.set_clipboard_files(item[1])
                        last_key, last_files = None, tuple(item[1])
                        log.info("Files ready to paste: %s",
                                 ", ".join(Path(p).name for p in item[1]))
                    last_seq = b.clipboard_seq()
                seq = b.clipboard_seq()
                if seq == last_seq:
                    continue
                last_seq = seq
                paths = b.get_clipboard_files() if self.cfg.share_files else None
                if paths:
                    if tuple(paths) != last_files:
                        last_files, last_key = tuple(paths), None
                        self._offer_files(paths)
                    continue
                last_files = None
                if not self.cfg.clipboard:
                    continue
                fmts = {k: v for k, v in b.get_clipboard_formats().items() if v}
                text = (b.get_clipboard_text() or "").replace("\r\n", "\n")
                if text:
                    fmts["text"] = text
                key = _clip_key(fmts)
                if not fmts or key == last_key:
                    continue
                last_key = key
                if self.conns:
                    self._share_clipboard(fmts)
            except Exception:
                log.exception("clipboard error")
                time.sleep(1)

    # =====================================================================
    # copying files (see files.py)
    # =====================================================================
    def _share_clipboard(self, fmts: dict) -> None:
        """Send what was just copied (text, formatting, an image) to the others."""
        limit = self.cfg.clipboard_max_bytes
        if "png" in fmts:
            # images can be big: offer them, like files, so the mouse never waits
            entries = []
            for k in fx.DATA_FORMATS:
                if k in fmts:
                    v = fmts[k] if k == "png" else fmts[k].encode("utf-8")
                    entries.append((k, len(v), v))
            total = sum(e[1] for e in entries)
            if total > fx.MAX_DATA:
                log.info("Copied image too large to share (%s)", fx.human(total))
                return
            oid = fx.new_offer_id()
            with self._lock:
                self._offers[oid] = entries
                while len(self._offers) > 3:
                    self._offers.pop(next(iter(self._offers)))
            log.info("Offering copied %s", _clip_desc(fmts))
            self._broadcast({"t": "files", "kind": "data", "id": oid, "names": ["image"],
                             "count": 1, "size": total, "port": self.listen_port})
            return
        msg: dict = {"t": "clip", "text": fmts.get("text", "")}
        size = len(msg["text"].encode("utf-8"))
        if size > limit:
            log.info("Clipboard text too large to share (%d bytes)", size)
            return
        for k in ("html", "rtf"):     # formatting, if it fits
            if k in fmts and size + len(fmts[k].encode("utf-8")) <= limit:
                msg[k] = fmts[k]
                size += len(fmts[k].encode("utf-8"))
        log.info("Clipboard sent (%s)", _clip_desc(msg))
        self._broadcast(msg)

    def _make_offer(self, paths: List[str]) -> Optional[dict]:
        """Get files ready to be fetched by another computer; returns the offer."""
        try:
            entries, total = fx.build_manifest(paths, self.cfg.files_max_mb * 1024 * 1024)
        except (fx.TransferError, OSError) as e:
            log.info("Files not shared: %s", e)
            return None
        if not entries:
            return None
        oid = fx.new_offer_id()
        with self._lock:
            self._offers[oid] = entries
            while len(self._offers) > 3:
                self._offers.pop(next(iter(self._offers)))
        names = [rel for rel, _, _ in entries if "/" not in rel]
        return {"id": oid, "names": names[:20], "count": len(names), "size": total,
                "port": self.listen_port, "src": self.id}

    def _offer_files(self, paths: List[str]) -> None:
        """Files were copied here: tell the other computers they can have them."""
        if not self.conns:
            return
        offer = self._make_offer(paths)
        if offer:
            log.info("Offering copied files: %s",
                     fx.describe(offer["names"], offer["count"], offer["size"]))
            self._broadcast(dict(offer, t="files"))

    def _serve_files(self, conn: Connection) -> None:
        """Another computer is fetching files we offered (runs on its own thread)."""
        try:
            with self._lock:
                offers = dict(self._offers)
            fx.serve(conn, offers)
        except (OSError, ConnectionError, ProtocolError, AuthError, fx.TransferError,
                ValueError) as e:
            log.info("Sending files to %s stopped: %s", conn.peer.name, e)
        finally:
            conn.close()

    def _parse_offer(self, pid: str, msg: dict, kind: str) -> Optional[dict]:
        # fetch from the computer that has the files (it may not be the sender)
        src = str(msg.get("src") or pid)
        conn = self.conns.get(src) or self.conns.get(pid)
        if not conn:
            return None
        try:
            return {"id": str(msg["id"]), "kind": kind, "pid": conn.peer.id,
                    "from": conn.peer.name, "host": conn.address, "port": int(msg["port"]),
                    "names": [str(n) for n in msg.get("names", [])],
                    "count": int(msg.get("count", 0)), "size": int(msg.get("size", 0))}
        except (KeyError, TypeError, ValueError):
            return None

    def _on_files_offer(self, pid: str, msg: dict) -> None:
        kind = "data" if msg.get("kind") == "data" else "files"
        if not (self.cfg.clipboard if kind == "data" else self.cfg.share_files):
            return
        offer = self._parse_offer(pid, msg, kind)
        if offer is None:
            return
        self._incoming = offer
        log.info("%s copied %s", offer["from"], _offer_desc(offer))
        self._maybe_fetch(here=False)

    # -- dragging files across the edge ----------------------------------------------
    def _drag_enabled(self) -> bool:
        return bool(self.cfg.drag_drop and self.cfg.share_files)

    def _drag_to(self, pid: str, x: float, y: float, side: str, tx: float, ty: float) -> bool:
        """The pointer pushes against an edge toward `pid` with the left button
        held (hook thread).  If it's a file drag, take it across."""
        if self._drag_busy:
            return True
        back = self._drag_back(pid)
        if back:
            self._drag_busy = True
            threading.Thread(target=self._drag_back_local, args=(pid, x, y, side, tx, ty, back),
                             daemon=True, name="osm-drag").start()
            return True
        files = self.backend.drag_files(x, y)
        if not files:
            return False            # not a file drag (or not known yet): let the OS see it
        self._drag_busy = True
        threading.Thread(target=self._drag_out, args=(pid, x, y, side, tx, ty, files),
                         daemon=True, name="osm-drag").start()
        return True

    def _drag_out(self, pid, x, y, side, tx, ty, files) -> None:
        offer = self._make_offer(files)
        if not offer:
            return                  # stays busy until the button is let go
        self._drag_offers.add(offer["id"])
        log.info("Dragging %s to %s", fx.describe(offer["names"], offer["count"], offer["size"]),
                 self.machine_meta.get(pid, {}).get("name", pid))
        self.backend.cancel_drag(None)
        with self._lock:
            if self.mode != Mode.LOCAL or pid not in self.conns:
                return
            self._buttons_down.discard("left")       # it's held over there now
            self._switch_to(pid, x, y, side, tx, ty, drag=offer)
        self._drag_busy = False

    def _drag_back(self, to: str) -> Optional[dict]:
        """Carrying a drag that came from `to`, back toward it: the drag that
        hands it the files it already has."""
        offer = self._drag_in
        if not offer or not offer.get("started") or offer.get("local") or offer["pid"] != to:
            return None
        return {"id": offer["id"], "src": offer["pid"], "port": offer["port"],
                "names": offer["names"], "count": offer["count"], "size": offer["size"]}

    def _drag_back_local(self, pid, x, y, side, tx, ty, back) -> None:
        log.info("Dragging %s back to %s", _offer_desc(self._drag_in or back),
                 self.machine_meta.get(pid, {}).get("name", pid))
        with self._lock:
            self._drag_in = None
        self.backend.cancel_drag(None)               # ends our drag: nothing is dropped
        with self._lock:
            if self.mode != Mode.LOCAL or pid not in self.conns:
                return
            self._buttons_down.discard("left")
            self._switch_to(pid, x, y, side, tx, ty, drag=back)
        self._drag_busy = False

    def _drag_returned(self, drag: dict) -> None:
        """A drag of our own files came back: pick them up again here."""
        oid = str(drag.get("id", ""))
        with self._lock:
            entries = self._offers.get(oid)
        if not entries:
            return
        paths = [str(src) for rel, _size, src in entries
                 if "/" not in rel and isinstance(src, (str, Path))]
        if not paths:
            return
        offer = {"id": oid, "kind": "files", "pid": self.id, "from": self.cfg.name,
                 "port": self.listen_port, "names": [Path(p).name for p in paths],
                 "count": len(paths), "size": int(drag.get("size", 0)), "drag": True,
                 "local": True}
        self._drag_in = offer
        log.info("%s came back", _offer_desc(offer))

        def go():
            # the button press follows the pointer's arrival: wait for it
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and self._drag_in is offer:
                if ((self.mode == Mode.CONTROLLED and "left" in self._injected_buttons)
                        or (self.mode == Mode.LOCAL and "left" in self._phys_buttons)):
                    break
                time.sleep(0.01)
            if self._drag_in is offer:
                self._finish_drag(offer, paths, _offer_desc(offer))
        threading.Thread(target=go, daemon=True, name="osm-drag").start()

    def _drag_arrived(self, pid: str, drag: dict) -> None:
        """Files are being dragged onto this computer: fetch them, then carry on
        the drag here (if the button is still held by then)."""
        if not self._drag_enabled():
            return
        if str(drag.get("src", "")) == self.id:
            self._drag_returned(drag)
            return
        offer = self._parse_offer(pid, drag, "files")
        if offer is None:
            return
        offer["drag"] = True
        self._drag_in = offer
        self._incoming = offer
        log.info("%s is dragging %s here", offer["from"], _offer_desc(offer))
        self._maybe_fetch(here=True)

    def _finish_drag(self, offer: dict, paths: List[str], what: str) -> None:
        with self._lock:
            held = ((self.mode == Mode.CONTROLLED and "left" in self._injected_buttons)
                    or (self.mode == Mode.LOCAL and "left" in self._phys_buttons))
            ok = self._drag_in is offer and not offer.get("released") and held
            if ok:
                offer["started"] = True
            pos = self._vpos if self.mode == Mode.CONTROLLED else None
        if ok:
            x, y = pos or self.backend.cursor_pos()
            self._drag_start_at = (x, y)
            # hold the pointer still until the press lands on the drag pad
            self._drag_hold = time.monotonic() + DRAG_HOLD
            log.info("Drop %s wherever you like", what)
            # a drag of our own files that came back carries on as the OS's own
            # drag (its usual default: e.g. a move on the same drive, nothing in
            # the same folder); files from elsewhere are copied by default
            self.backend.start_drag(paths, x, y,
                                    lambda result: self._dropped(offer, paths, result),
                                    native=bool(offer.get("local")))
        else:
            log.info("The button was let go before %s arrived: paste them instead", what)
            if self._drag_in is offer:
                self._drag_in = None
            self._clip_in.put(("files", paths, offer["id"]))

    def _dropped(self, offer: dict, paths: List[str], result: Optional[str]) -> None:
        """Files dragged in from another computer were dropped here (or the
        drag couldn't be started: "failed"; "started" comes first, on the press)."""
        if result in ("started", "failed"):
            self._drag_hold = 0.0                 # the pointer may move again
        if result == "started":
            return
        if result == "failed":
            if offer.get("local"):
                with self._lock:
                    if self._drag_in is offer:
                        self._drag_in = None
                    self._injected_buttons.discard("left")
                self.backend.cancel_drag(None)
                return
            threading.Thread(target=self._drag_failed, args=(offer, paths), daemon=True,
                             name="osm-drag").start()
            return
        if offer.get("local"):
            return
        if result == "move":
            # moved: the originals go to the Recycle Bin / Trash over there
            self._send(offer["pid"], {"t": "moved", "id": offer["id"]})
        elif result == "link":
            fx.keep(self.files_dir, offer["id"])
            log.info("Kept the received copy of %s: the shortcut points to it",
                     _offer_desc(offer))

    def _drag_failed(self, offer: dict, paths: List[str]) -> None:
        """Our press missed the drag pad and may have grabbed something else:
        cancel that (Esc), let go, and offer the files for pasting instead."""
        with self._lock:
            if self._drag_in is offer:
                self._drag_in = None
            self._injected_buttons.discard("left")
        self.backend.cancel_drag(None)
        log.info("Paste %s instead", _offer_desc(offer))
        self._clip_in.put(("files", paths, offer["id"]))

    def _on_moved(self, pid: str, oid: str) -> None:
        """Files dragged from here were moved (not copied) on the other computer."""
        with self._lock:
            if oid not in self._drag_offers:
                return               # only ever for files that were dragged away
            self._drag_offers.discard(oid)
            entries = self._offers.pop(oid, None)
        if not entries:
            return
        tops = [str(src) for rel, _size, src in entries
                if "/" not in rel and isinstance(src, (str, Path))]
        if not tops:
            return
        c = self.conns.get(pid)
        who = c.peer.name if c else pid

        def run():
            if self.backend.trash(tops):
                log.info("Moved %s to %s: the originals are in the %s", _names(tops), who,
                         "Trash" if sys.platform == "darwin" else "Recycle Bin")
            else:
                log.warning("Moved %s to %s, but the originals could not be put in the bin",
                            _names(tops), who)
        threading.Thread(target=run, daemon=True, name="osm-trash").start()

    def transfer_text(self) -> Optional[str]:
        """A line about the latest file copy, while it is news."""
        t = self.transfer
        if not t:
            return None
        if t["state"] == "receiving":
            pct = 100 * t["done"] // t["total"] if t["total"] else 0
            return f"Receiving {t['what']} from {t['from']}: {pct}%"
        age = time.time() - t.get("at", 0)
        if t["state"] == "done" and age < 15:
            return f"{t['what']} ready to paste"
        if t["state"] == "failed" and age < 60:
            return f"Could not receive {t['what']}: {t.get('error', '')}"
        return None

    def _pointer_arrived(self) -> None:
        """The pointer is now on this computer: get offered files the user may paste."""
        if self._incoming is not None:
            self._call_later(lambda: self._maybe_fetch(here=True))

    def _maybe_fetch(self, here: bool) -> None:
        offer = self._incoming
        if offer is None or offer.get("done") or self._stop.is_set():
            return
        small = offer["size"] <= self.cfg.files_prefetch_mb * 1024 * 1024
        if not (small or (here and self.mode != Mode.CONTROLLING)):
            return   # big: wait until the pointer is here, where it may be pasted
        with self._lock:
            if self._fetching is not None:
                if self._fetching["id"] == offer["id"]:
                    return
                self._fetching["cancel"] = True
            offer["cancel"] = False
            self._fetching = offer
        threading.Thread(target=self._fetch, args=(offer,), daemon=True,
                         name="osm-fetch").start()

    def _fetch(self, offer: dict) -> None:
        what = _offer_desc(offer)
        self.transfer = {"state": "receiving", "what": what, "from": offer["from"],
                         "done": 0, "total": offer["size"]}
        t0 = time.monotonic()
        conn = None
        try:
            sock = socket.create_connection((offer["host"], offer["port"]), timeout=5)
            conn = Connection.establish(sock, initiator=True, my_id=self.id,
                                        my_name=self.cfg.name, my_os=self.os_name,
                                        psk=self.psk, address=offer["host"], purpose="files")

            def progress(done: int, total: int) -> None:
                if self.transfer is not None:
                    self.transfer = dict(self.transfer, done=done, total=total)

            def cancelled() -> bool:
                return bool(offer.get("cancel")) or self._stop.is_set()

            if offer["kind"] == "data":
                blobs = fx.receive_data(conn, offer["id"], progress, cancelled)
                offer["done"] = True
                fmts = {k: (v if k == "png" else v.decode("utf-8", "replace"))
                        for k, v in blobs.items()}
                log.info("Received %s from %s in %.1f s", what, offer["from"],
                         time.monotonic() - t0)
                self.transfer = None
                self._clip_in.put(("formats", fmts, offer["id"]))
                return
            paths = fx.receive(conn, offer["id"], self.files_dir, progress, cancelled)
            offer["done"] = True
            log.info("Received %s from %s in %.1f s", what, offer["from"],
                     time.monotonic() - t0)
            self.transfer = {"state": "done", "what": what, "from": offer["from"],
                             "done": offer["size"], "total": offer["size"], "at": time.time()}
            fx.cleanup(self.files_dir, keep=fx.KEEP_OFFERS + 1)
            if offer.get("drag"):
                self._finish_drag(offer, paths, what)
            else:
                self._clip_in.put(("files", paths, offer["id"]))
        except fx.Cancelled:
            log.info("Stopped receiving %s (something newer was copied)", what)
            self.transfer = None
        except (OSError, ConnectionError, ProtocolError, AuthError, fx.TransferError,
                ValueError, KeyError) as e:
            log.warning("Could not receive %s from %s: %s", what, offer["from"], e)
            self.transfer = {"state": "failed", "what": what, "from": offer["from"],
                             "error": str(e), "at": time.time()}
        finally:
            if conn:
                conn.close()
            with self._lock:
                if self._fetching is offer:
                    self._fetching = None

    # =====================================================================
    # incoming messages
    # =====================================================================
    def _on_pong(self, pid: str, ts: float) -> None:
        rtt = (time.monotonic() - ts) * 1000
        self._rtt[pid] = rtt
        now = time.monotonic()
        if rtt > 250 and now - self._slow_logged > 10:
            self._slow_logged = now
            c = self.conns.get(pid)
            log.warning("Slow link to %s: %.0f ms round trip", c.peer.name if c else pid, rtt)

    def _handle(self, pid: str, msg: dict) -> None:
        t = msg.get("t")
        if t == "ping":
            if "ts" in msg:
                self._send(pid, {"t": "pong", "ts": msg["ts"]})
            return
        if t == "pong":
            self._on_pong(pid, float(msg["ts"]))
            return
        if t == "m":
            if self.mode == Mode.CONTROLLED and self.controller == pid:
                if self._enter_t:
                    gap = (time.monotonic() - self._enter_t) * 1000
                    self._enter_t = 0.0
                    if gap > 150:
                        log.warning("First movement arrived %.0f ms after the pointer did", gap)
                t0 = time.monotonic()
                self._active()
                self._apply_move(float(msg["x"]), float(msg["y"]))
                took = (time.monotonic() - t0) * 1000
                if took > 50:
                    log.warning("Moving the pointer took %.0f ms", took)
            return
        if t == "k":
            if self.mode == Mode.CONTROLLED and self.controller == pid:
                self._active()
                self._apply_key(str(msg["k"]), bool(msg["d"]))
            return
        if t == "b":
            if self.mode == Mode.CONTROLLED and self.controller == pid:
                self._apply_button(str(msg["b"]), bool(msg["d"]))
            return
        if t == "w":
            if self.mode == Mode.CONTROLLED and self.controller == pid:
                self._apply_wheel(float(msg["x"]), float(msg["y"]))
            return
        if t == "enter":
            t0 = time.monotonic()
            if msg.get("keep"):                # resumed after a restart: stay put
                x, y = self.backend.cursor_pos()
            else:
                x, y = float(msg["x"]), float(msg["y"])
            self._on_enter(pid, x, y)
            if isinstance(msg.get("drag"), dict):
                self._drag_arrived(pid, msg["drag"])
            self._enter_t = time.monotonic()
            c = self.conns.get(pid)
            log.info("Pointer arrived from %s (placed in %.0f ms)",
                     c.peer.name if c else pid, (self._enter_t - t0) * 1000)
            return
        if t == "exit":
            with self._lock:
                if self.mode == Mode.CONTROLLED and self.controller == pid:
                    self._release_injected()
                    self.controller = None
                    self._set_mode(Mode.LOCAL)
            return
        if t == "leave":
            drag = msg.get("drag") if isinstance(msg.get("drag"), dict) else None
            self._on_leave(pid, str(msg.get("to", "")), float(msg["x"]), float(msg["y"]), drag)
            return
        if t == "release":
            with self._lock:
                if self.mode == Mode.CONTROLLING and self.target == pid:
                    log.info("%s took its pointer back (its own mouse or trackpad moved)",
                             self._peer_name(pid))
                    self._go_home(center=False, notify=False)
            return
        if t == "locate":
            self._spot()
            return
        if t == "spot":
            self._show_spot(float(msg["x"]), float(msg["y"]), pid)
            return
        if t == "clip":
            if self.cfg.clipboard:
                self._incoming = None          # newer than any offered files
                fmts = {k: msg[k] for k in ("text", "html", "rtf") if isinstance(msg.get(k), str)}
                self._clip_in.put(("formats", fmts, None))
            return
        if t == "files":
            self._on_files_offer(pid, msg)
            return
        if t == "moved":
            self._on_moved(pid, str(msg.get("id", "")))
            return
        if t == "screens":
            self._on_peer_screens(pid, _rects(msg.get("rects")))
            return
        if t == "locked":
            if msg.get("v") and not msg.get("usable"):
                self._peer_locked.add(pid)
            else:
                self._peer_locked.discard(pid)
            return
        if t == "layout":
            self._on_peer_layout(msg.get("layout"))
            return
        log.debug("ignoring unknown message %r", t)

    # -- target side ---------------------------------------------------------
    def _on_enter(self, pid: str, x: float, y: float) -> None:
        with self._lock:
            if self.mode == Mode.CONTROLLING:
                # Both pointers crossed at once; the incoming one wins.
                self._go_home(center=True, notify=True)
            elif self.mode == Mode.CONTROLLED and self.controller != pid:
                self._release_injected()
                old = self.controller
                if old:
                    self._send(old, {"t": "release"})
            conn = self.conns.get(pid)
            self.controller = pid
            self._controller_os = conn.peer.os if conn else ""
            x, y = geometry.clamp(self.screens, x, y)
            self._vpos = (x, y)
            self._set_mode(Mode.CONTROLLED)
        self.backend.inject_move(x, y, 0, 0)
        self._active(force=True)     # wake the display if it was off
        self._pointer_arrived()
        log.debug("controlled by %s", conn.peer.name if conn else pid)

    def _apply_move(self, dx: float, dy: float) -> None:
        if self._drag_hold and time.monotonic() < self._drag_hold:
            return                                # a drag is starting right here
        dx *= self.cfg.mouse_speed
        dy *= self.cfg.mouse_speed
        x0, y0 = self._vpos
        nx, ny = x0 + dx, y0 + dy
        self._ctrail = (self._ctrail + [(dx, dy)])[-TRAIL:]
        cx, cy = geometry.clamp(self.screens, nx, ny)
        dragging = (self._injected_buttons == {"left"} and self._drag_enabled()
                    and (self._drag_in is None or bool(self._drag_in.get("started"))))
        if (nx, ny) != (cx, cy) and (not self._injected_buttons or dragging) \
                and self._switch_key_held(self._injected_keys | self._injected_raw):
            # Pushing past one of our edges: is another computer there?
            direction = (sum(d[0] for d in self._ctrail), sum(d[1] for d in self._ctrail))
            for side, beyond in (("left", nx < cx), ("right", nx > cx),
                                 ("top", ny < cy), ("bottom", ny > cy)):
                if not beyond or not geometry.at_edge(self.screens, cx, cy, side):
                    continue
                hit = self.world.find_target(self.id, cx, cy, side, direction, inset=2,
                                             **self.edge_options)
                if hit and hit[0] != self.id:
                    if dragging:
                        if self._drag_out_controlled(hit[0], cx, cy, hit[1], hit[2]):
                            return
                        break
                    self._hand_off(hit[0], hit[1], hit[2])
                    return
                if hit and dragging:
                    break
                if hit:                       # jumped / wrapped onto our own displays
                    self._ctrail = []
                    cx, cy = hit[1], hit[2]
                    break
        self._vpos = (cx, cy)
        self.backend.inject_move(cx, cy, dx, dy)

    def _switch_key_held(self, keys: set) -> bool:
        """Our "only switch while this key is held" setting. It applies to the
        pointer leaving us, whoever's mouse is moving it."""
        mod = self.cfg.switch_modifier
        return not mod or mod in {generic(k) for k in keys}

    def _drag_out_controlled(self, to: str, cx: float, cy: float, tx: float, ty: float) -> bool:
        """Files dragged here (by the controller's mouse) leave across our edge."""
        back = self._drag_back(to)
        if back:
            log.info("Dragging %s back to %s", _offer_desc(self._drag_in),
                     self.machine_meta.get(to, {}).get("name", to))
            self._drag_in = None
            self._injected_buttons.discard("left")
            self.backend.cancel_drag(self._drag_start_at)   # let go on our own pad: no-op
            self._hand_off(to, tx, ty, drag=back)
            return True
        if self._drag_in is not None:
            return False              # carrying someone else's drag: no further for now
        files = self.backend.drag_files(cx, cy)
        if not files:
            return False
        offer = self._make_offer(files)
        if not offer:
            return False
        self._drag_offers.add(offer["id"])
        log.info("Dragging %s to %s", fx.describe(offer["names"], offer["count"], offer["size"]),
                 self.machine_meta.get(to, {}).get("name", to))
        self._injected_buttons.discard("left")
        self.backend.cancel_drag(self._drag_origin)     # drop back where it started: no-op
        self._hand_off(to, tx, ty, drag=offer)
        return True

    def _peer_name(self, pid: str) -> str:
        conn = self.conns.get(pid)
        if conn:
            return conn.peer.name
        return self.machine_meta.get(pid, {}).get("name", pid)

    def _hand_off(self, to: str, x: float, y: float, drag: Optional[dict] = None) -> None:
        """The pointer leaves us for machine `to` (the controller or another)."""
        with self._lock:
            if self.mode != Mode.CONTROLLED:
                return
            pid = self.controller
            self._release_injected()
            self.controller = None
            self._set_mode(Mode.LOCAL)
        log.info("Pointer leaves for %s at %d,%d", self._peer_name(to), x, y)
        if pid:
            msg = {"t": "leave", "to": to, "x": x, "y": y}
            if drag:
                msg["drag"] = drag
            self._send(pid, msg)

    def _remap_key(self, name: str) -> str:
        """Apply the shared keyboard-shortcut style to keys from another OS
        (see keymap.translate_modifier)."""
        return translate_modifier(name, self.shortcut_style, self._controller_os, self.os_name)

    @property
    def shortcut_style(self) -> str:
        style = self.cfg.layout.get("shortcuts", "system")
        return style if style in SHORTCUT_STYLES else "system"

    @property
    def edge_options(self) -> dict:
        saved = self.cfg.layout.get("edges") or {}
        return {k: bool(saved.get(k, False)) for k in EDGE_OPTIONS}

    def set_edge_options(self, changes: dict) -> None:
        """Shared setting: stored in the synced layout document."""
        with self._lock:
            opts = self.edge_options
            new_opts = dict(opts, **{k: bool(v) for k, v in changes.items() if k in EDGE_OPTIONS})
            if new_opts == opts:
                return
            new = copy.deepcopy(self.cfg.layout)
            new["edges"] = new_opts
            new["version"] = new.get("version", 0) + 1
            new["by"] = self.id
            self._adopt_layout(new, broadcast=True)

    def set_shortcut_style(self, style: str) -> None:
        """Shared setting: stored in the synced layout document."""
        if style not in SHORTCUT_STYLES:
            return
        with self._lock:
            if self.shortcut_style == style:
                return
            new = copy.deepcopy(self.cfg.layout)
            new["shortcuts"] = style
            new["version"] = new.get("version", 0) + 1
            new["by"] = self.id
            self._adopt_layout(new, broadcast=True)

    def _apply_key(self, name: str, down: bool) -> None:
        mapped = self._remap_key(name)
        if mapped in MODIFIERS or name in MODIFIERS:
            # modifier names only (never letters), to diagnose shortcut mapping
            log.debug("key %s %s -> %s", name, "down" if down else "up", mapped)
        if down:
            self._injected_keys.add(mapped)
            self._injected_raw.add(name)
        else:
            self._injected_keys.discard(mapped)
            self._injected_raw.discard(name)
        name = mapped
        self.backend.inject_key(name, down)

    def _apply_button(self, button: str, down: bool) -> None:
        drag = self._drag_in
        if button == "left" and drag is not None:
            if not drag.get("started"):
                # files are still on their way: hold the press until they're here
                if down:
                    self._injected_buttons.add("left")
                else:
                    self._injected_buttons.discard("left")
                    drag["released"] = True
                return
            if not down:
                self._drag_in = None               # this release drops them
        if button == "left" and down:
            self._drag_origin = self._vpos
        if down:
            self._injected_buttons.add(button)
        else:
            self._injected_buttons.discard(button)
        self.backend.inject_button(button, down)

    def _apply_wheel(self, dx: float, dy: float) -> None:
        k = self.cfg.scroll_speed * (-1 if self.cfg.invert_scroll else 1)
        self.backend.inject_wheel(dx * k, dy * k)

    def _release_injected(self) -> None:
        """Let go of everything the controller was holding down on us."""
        for b in list(self._injected_buttons):
            try:
                self.backend.inject_button(b, False)
            except Exception:
                log.exception("releasing button")
        self._injected_buttons.clear()
        if self._drag_in is not None:
            self._drag_in["released"] = True
            self._drag_in = None
        # modifiers last, so e.g. Ctrl isn't released before the key it modifies
        keys = sorted(self._injected_keys, key=lambda k: k in MODIFIERS)
        for k in keys:
            try:
                self.backend.inject_key(k, False)
            except Exception:
                log.exception("releasing key")
        self._injected_keys.clear()
        self._injected_raw.clear()

    # -- controller side -------------------------------------------------------
    def _switch_to(self, pid: str, x: float, y: float, side: str,
                   tx: float, ty: float, drag: Optional[dict] = None) -> None:
        """Hand our pointer to `pid`, landing at its local (tx, ty).
        Called on the hook thread."""
        with self._lock:
            if self.mode != Mode.LOCAL or pid not in self.conns:
                return
            self._exit_point = (x, y)
            self._exit_side = side
            self.target = pid
            self._set_mode(Mode.CONTROLLING)
            self.backend.begin_capture()
        if drag:
            self._send(pid, {"t": "enter", "x": tx, "y": ty, "drag": drag})
            self._send(pid, {"t": "b", "b": "left", "d": True})    # still holding it
        else:
            self._send(pid, {"t": "enter", "x": tx, "y": ty})
        if self.cfg.hide_cursor:
            self._call_later(lambda: self.backend.set_cursor_hidden(True)
                             if self.mode == Mode.CONTROLLING else None)
        c = self.conns.get(pid)
        log.info("Pointer -> %s (link delay %s)", c.peer.name if c else pid,
                 f"{self._rtt[pid]:.0f} ms" if pid in self._rtt else "unknown")

    def _on_leave(self, pid: str, to: str, x: float, y: float,
                  drag: Optional[dict] = None) -> None:
        with self._lock:
            if self.mode != Mode.CONTROLLING or self.target != pid:
                return
            if to == self.id:
                self._go_home(at=(x, y), notify=False)
                if drag:
                    if "left" in self._phys_buttons:
                        self._buttons_down.add("left")
                    self._drag_arrived(pid, drag)
            elif to in self.conns:
                # walk on to a third computer; we stay in control
                self.target = to
                if drag:
                    self._send(to, {"t": "enter", "x": x, "y": y, "drag": drag})
                    self._send(to, {"t": "b", "b": "left", "d": True})
                else:
                    self._send(to, {"t": "enter", "x": x, "y": y})
            else:
                self._go_home(center=True, notify=False)

    def _go_home(self, *, center: bool = False, at: Optional[tuple] = None,
                 notify: bool) -> None:
        """Take the pointer back from the target. Caller holds the lock."""
        self._resume = None
        if self.mode != Mode.CONTROLLING:
            return
        pid = self.target
        if at is not None:
            x, y = geometry.clamp(self.screens, *at)
        elif center:
            x, y = geometry.primary_center(self.screens)
        else:  # back where we left, a few pixels inside the edge
            sx, sy = {"left": (1, 0), "right": (-1, 0), "top": (0, 1), "bottom": (0, -1)}[self._exit_side]
            x, y = geometry.clamp(self.screens, self._exit_point[0] + 3 * sx,
                                  self._exit_point[1] + 3 * sy)
        self.target = None
        self._set_mode(Mode.LOCAL)
        self.backend.end_capture(x, y)
        self._pointer_arrived()
        if self.cfg.hide_cursor:
            self._call_later(lambda: self.backend.set_cursor_hidden(False)
                             if self.mode != Mode.CONTROLLING else None)
        if notify and pid:
            self._send(pid, {"t": "exit"})

    # -- "where is my pointer?" ---------------------------------------------------
    def _gesture_enabled(self, kind: str) -> bool:
        return bool(self.cfg.highlight_pointer and getattr(self.cfg, "highlight_" + kind, False))

    def locate_pointer(self) -> None:
        """Spotlight the pointer, on whichever computer it is, and point every
        display of every computer at it."""
        with self._lock:
            target = self.target if self.mode == Mode.CONTROLLING else None
        if target:
            self._send(target, {"t": "locate"})   # the pointer's owner knows where it is
        else:
            self._spot()

    def _spot(self) -> None:
        """We own the pointer: tell everyone where it is."""
        x, y = self._vpos if self.mode == Mode.CONTROLLED else self.backend.cursor_pos()
        world = self.world
        if self.id not in world.machines:
            return
        gx, gy = world.to_global(self.id, x, y)
        self._broadcast({"t": "spot", "x": gx, "y": gy})
        self._show_spot(gx, gy, self.id)

    def _show_spot(self, gx: float, gy: float, owner: str) -> None:
        if not self.cfg.highlight_pointer:
            return
        world = self.world
        if self.id not in world.machines:
            return
        lx, ly = world.to_local(self.id, gx, gy)
        mine = owner == self.id
        arrows = [(r, (lx, ly)) for r in self.screens if not (mine and r.contains(lx, ly))]
        try:
            self.backend.show_locator((lx, ly) if mine else None, arrows,
                                      self._pointer_now if mine else None)
        except Exception:
            log.exception("showing the pointer highlight")

    def _pointer_now(self) -> tuple:
        return self._vpos if self.mode == Mode.CONTROLLED else self.backend.cursor_pos()

    def go_home(self) -> None:
        with self._lock:
            self._go_home(center=True, notify=True)

    # =====================================================================
    # InputHandler (hook thread - keep it fast)
    # =====================================================================
    def on_mouse_move(self, x: float, y: float, dx: float, dy: float) -> bool:
        mode = self.mode
        if (mode == Mode.LOCAL and self._drag_hold
                and time.monotonic() < self._drag_hold):
            return True                           # a drag is starting right here
        if mode == Mode.CONTROLLING:
            shaken = self._gestures.move(dx, dy)
            self._last_xy = None
        else:
            last, self._last_xy = self._last_xy, (x, y)
            shaken = bool(last) and self._gestures.move(x - last[0], y - last[1])
        if shaken:
            self._call_later(self.locate_pointer)
        if mode == Mode.CONTROLLING:
            if dx or dy:
                self._out.put(("send", self.target, {"t": "m", "x": dx, "y": dy}))
            self._active()
            return True
        if mode == Mode.CONTROLLED:
            vx, vy = self._vpos
            if abs(x - vx) + abs(y - vy) <= TAKEOVER_PX:
                return False
            log.info("This computer's own mouse or trackpad moved (%d px off): taking the "
                     "pointer back", abs(x - vx) + abs(y - vy))
            self._take_back()
        raw = (x, y)
        self._trail = (self._trail + [raw])[-TRAIL:]
        world = self.world
        opts = self.edge_options
        alone = len(world) < 2 and not (self.cfg.wake_on_lan and len(self.world_all) > 1)
        dragging = self._buttons_down == {"left"} and self._drag_enabled() and not alone
        if (self._buttons_down and not dragging) or (alone and not (opts["wrap_x"] or opts["wrap_y"])):
            return False
        if not self._switch_key_held(self._held):
            return False
        screens = self.screens
        sides = geometry.SIDES
        if not geometry.on_screen(screens, x, y):
            # A fast move reports where the pointer *would* go, past the edge,
            # before the OS holds it at the edge: use the edge point it overshot.
            cx, cy = geometry.clamp(screens, x, y)
            sides = [s for s, beyond in (("left", x < cx), ("right", x > cx),
                                         ("top", y < cy), ("bottom", y > cy)) if beyond]
            x, y = cx, cy
        first = self._trail[0]
        direction = (raw[0] - first[0], raw[1] - first[1])
        for side in sides:
            if not geometry.at_edge(screens, x, y, side) or self._in_corner(x, y, side):
                continue
            hit = world.find_target(self.id, x, y, side, direction, inset=1, **opts)
            if not hit:
                self._wake_toward(x, y, side, direction, opts)
                continue
            if hit[0] in self._peer_locked:
                continue      # a lock screen our input can't reach
            if dragging:
                if hit[0] == self.id:
                    return False              # no jumping around mid-drag
                return self._drag_to(hit[0], x, y, side, hit[1], hit[2])
            if hit[0] == self.id:             # jumped / wrapped onto our own displays
                self._trail = []
                self.backend.warp_cursor(hit[1], hit[2])
            else:
                self._switch_to(hit[0], x, y, side, hit[1], hit[2])
            return True
        return False

    def _in_corner(self, x: float, y: float, side: str) -> bool:
        if not self.cfg.prevent_corners:
            return False
        c = self.cfg.corner_size
        for s in self.screens:
            if s.contains(x, y):
                if side in ("left", "right"):
                    return y < s.y + c or y > s.bottom - 1 - c
                return x < s.x + c or x > s.right - 1 - c
        return False

    def _take_back(self) -> None:
        """The local user touched this machine's own mouse while controlled."""
        with self._lock:
            if self.mode != Mode.CONTROLLED:
                return
            pid = self.controller
            self._release_injected()
            self.controller = None
            self._set_mode(Mode.LOCAL)
        if pid:
            self._send(pid, {"t": "release"})
        self._pointer_arrived()

    def on_mouse_button(self, button: str, down: bool) -> bool:
        if down:
            self._phys_buttons.add(button)
        else:
            self._phys_buttons.discard(button)
            if button == "left":
                self._drag_busy = False
                drag = self._drag_in
                if drag is not None and self.mode == Mode.LOCAL:
                    if not drag.get("started"):
                        drag["released"] = True
                    self._drag_in = None
        if self.mode == Mode.CONTROLLING:
            self._out.put(("send", self.target, {"t": "b", "b": button, "d": down}))
            return True
        if self.mode == Mode.CONTROLLED and down:
            self._take_back()
        if down:
            self._buttons_down.add(button)
        else:
            self._buttons_down.discard(button)
        return False

    def on_wheel(self, dx: float, dy: float) -> bool:
        if self.mode == Mode.CONTROLLING:
            self._out.put(("send", self.target, {"t": "w", "x": dx, "y": dy}))
            return True
        return False

    def _panic_pressed(self, name: str, repeat: bool) -> bool:
        combo = _parse_combo(self.cfg.panic_key)
        if repeat or not combo or generic(name) not in combo:
            return False
        if not combo <= {generic(k) for k in self._held}:
            return False
        if not self.cfg.panic_double_press:
            return True
        now = time.monotonic()
        if now - self._panic_last <= DOUBLE_PRESS:
            self._panic_last = 0.0
            return True
        self._panic_last = now
        return False

    def on_key(self, name: Optional[str], down: bool) -> bool:
        controlling = self.mode == Mode.CONTROLLING
        if name is None:
            return controlling
        repeat = down and name in self._held
        if down:
            self._held.add(name)
        else:
            self._held.discard(name)
        if self._gestures.key(name, down, repeat):
            self._call_later(self.locate_pointer)   # runs after a panic "go home"

        if down and controlling and self._panic_pressed(name, repeat):
            log.info("Panic key pressed: pointer back to this computer")
            self.go_home()
            return True

        dest = self._key_dest.get(name)
        if down:
            if dest is None:
                dest = "remote" if controlling else "local"
                self._key_dest[name] = dest
        else:
            self._key_dest.pop(name, None)
            if dest is None:
                dest = "remote" if controlling else "local"

        if dest == "local":
            return False
        if controlling:
            self._out.put(("send", self.target, {"t": "k", "k": name, "d": down}))
            self._active()
            if down and name.startswith(("volume_", "media_")) and name not in self._media_seen:
                self._media_seen.add(name)
                log.info("Forwarding the %s key", name.replace("_", " "))
        return True  # remote key (or a stray release of one): never leak locally

    # =====================================================================
    # settings page API
    # =====================================================================
    def ui_state(self) -> dict:
        with self._lock:
            online = {self.id} | set(self.conns)
            machines = []
            for mid, screens in self.machine_screens.items():
                if not screens:
                    continue
                meta = self.machine_meta.get(mid, {})
                conn = self.conns.get(mid)
                machines.append({
                    "id": mid, "name": meta.get("name", "?"), "os": meta.get("os", ""),
                    "self": mid == self.id, "online": mid in online,
                    "address": conn.address if conn else None,
                    "screens": [list(r) for r in lay.normalize(screens)],
                    "pos": self.cfg.layout["pos"].get(mid),
                })
            machines.sort(key=lambda m: (not m["self"], m["name"].lower()))
            status = self.mode.value
            other = self.target if self.mode == Mode.CONTROLLING else self.controller
            settings = {k: getattr(self.cfg, k) for k in list(SETTINGS_LIVE) + list(SETTINGS_RESTART)
                        if k != "password"}
            settings["shortcuts"] = self.shortcut_style
            settings.update(self.edge_options)
            return {
                "self": self.id, "mode": status,
                "other": self.machine_meta.get(other, {}).get("name") if other else None,
                "machines": machines,
                "layout": {"name": self.cfg.layout.get("name", ""),
                           "version": self.cfg.layout.get("version", 0)},
                "settings": settings, "has_password": bool(self.cfg.password),
                "restart_pending": self.restart_pending,
                "peers": list(self.cfg.peers),
                "discovered": [{"id": pid, "name": n, "ip": ip}
                               for pid, (ip, _p, n, _s) in self._discovered.items()],
                "port": self.listen_port,
                "transfer": self.transfer_text(),
            }

    def ui_update_settings(self, changes: dict) -> bool:
        """Apply settings from the UI. Returns True if a restart is needed."""
        restart = False
        if "shortcuts" in changes:
            self.set_shortcut_style(str(changes["shortcuts"]))
        if any(k in changes for k in EDGE_OPTIONS):
            self.set_edge_options(changes)
        with self._lock:
            for key, value in changes.items():
                kind = SETTINGS_LIVE.get(key) or SETTINGS_RESTART.get(key)
                if kind is None:
                    continue
                try:
                    value = kind(value)
                except (TypeError, ValueError):
                    continue
                if key == "password" and not value:
                    continue
                if getattr(self.cfg, key) != value:
                    setattr(self.cfg, key, value)
                    restart |= key in SETTINGS_RESTART
                    if key in SETTINGS_RESTART:
                        self.restart_pending = True
                    if key == "name":
                        self.machine_meta[self.id]["name"] = value
            self._persist()
        return restart

    def ui_set_peers(self, peers: list) -> None:
        with self._lock:
            self.cfg.peers = [str(p).strip() for p in peers if str(p).strip()]
            self._persist()
