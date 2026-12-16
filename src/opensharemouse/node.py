"""The heart of OpenShareMouse: connections, screen switching and forwarding.

Every machine runs the same Node.  Roles are per-moment, not per-machine:

* LOCAL        - the pointer is on this machine and nothing is forwarded.
* CONTROLLING  - our physical mouse/keyboard drive another machine (target).
                 Local input is swallowed and sent over the network.
* CONTROLLED   - another machine (controller) drives us; we inject what it sends.

The machine being controlled owns its own pointer: the controller only sends
relative movement, and the target decides when the pointer walks back off the
edge it came in from.  That keeps both sides' screen geometry private and means
a lost connection can never leave a pointer stuck - the controller simply gets
its pointer back.

Messages (dicts with "t"):
  controller -> target : enter{side,frac} exit m{x,y} b{b,d} w{x,y} k{k,d}
  target -> controller : leave{frac}  release
  either way           : info{side} clip{text} ping
"""

from __future__ import annotations

import logging
import queue
import random
import socket
import threading
import time
from enum import Enum
from typing import Callable, Optional

from . import geometry
from .config import Config
from .crypto import AuthError, derive_psk, group_tag
from .discovery import Discovery
from .keymap import MODIFIERS, generic, swap_ctrl_meta
from .platform.base import Backend
from .protocol import Connection, ProtocolError

log = logging.getLogger("opensharemouse")

TAKEOVER_PX = 3          # local mouse movement that takes control back
PING_INTERVAL = 1.0
SCREEN_REFRESH = 2.0
CLIPBOARD_POLL = 0.3


class Mode(Enum):
    LOCAL = "local"
    CONTROLLING = "controlling"
    CONTROLLED = "controlled"


def _parse_hotkey(spec: str) -> frozenset[str]:
    return frozenset(generic(p.strip().lower()) for p in spec.split("+") if p.strip())


class Node:
    def __init__(self, cfg: Config, backend: Backend, *, enable_discovery: Optional[bool] = None):
        self.cfg = cfg
        self.backend = backend
        self.psk = derive_psk(cfg.password)
        self.group = group_tag(self.psk)
        self.os_name = backend.os_name
        self._discovery_enabled = cfg.discovery if enable_discovery is None else enable_discovery

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._listen_sock: Optional[socket.socket] = None
        self.listen_port: int = cfg.port

        # connections
        self.conns: dict[str, Connection] = {}
        self.peer_claims: dict[str, str] = {}            # peer id -> side they put us on
        self._host_peer: dict[str, str] = {}             # dial target -> peer id
        self._dialing: set[str] = set()
        self._next_dial: dict[str, float] = {}
        self._dial_backoff: dict[str, float] = {}
        self._discovered: dict[str, tuple[str, int, str, float]] = {}  # id -> ip,port,name,seen
        self._sides: dict[str, str] = {}                 # side -> peer id (connected only)
        self.discovery: Optional[Discovery] = None

        # outgoing work: ("send", peer_id, msg) | ("call", fn)
        self._out: "queue.SimpleQueue[tuple]" = queue.SimpleQueue()
        self._clip_in: "queue.SimpleQueue[str]" = queue.SimpleQueue()

        # state machine
        self.mode = Mode.LOCAL
        self.target: Optional[str] = None
        self.controller: Optional[str] = None
        self.screens = list(backend.screens())

        # controller-side bookkeeping (hook thread)
        self._buttons_down: set[str] = set()       # physical buttons held locally
        self._key_dest: dict[str, str] = {}        # key name -> "local" | "remote"
        self._held: set[str] = set()               # physical keys held (for hotkey)
        self._hotkey = _parse_hotkey(cfg.return_hotkey)
        self._exit_side = "right"
        self._exit_frac = 0.5

        # target-side bookkeeping
        self._vpos = (0.0, 0.0)
        self._entry_side = "left"
        self._injected_keys: set[str] = set()
        self._injected_buttons: set[str] = set()
        self._wheel_rem = [0.0, 0.0]
        self._controller_os = ""

        # observers (used by tests / future UI)
        self.on_state_change: Optional[Callable[[Mode], None]] = None

    # =====================================================================
    # lifecycle
    # =====================================================================
    def start(self) -> None:
        self._listen_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self._listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self._listen_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._listen_sock.bind(("0.0.0.0", self.cfg.port))
        except OSError as e:
            raise SystemExit(f"Cannot listen on TCP port {self.cfg.port}: {e}. "
                             "Is another copy of OpenShareMouse already running?")
        self._listen_sock.listen(8)
        self.listen_port = self._listen_sock.getsockname()[1]

        self.backend.start(self)

        for target, name in ((self._accept_loop, "accept"), (self._dial_loop, "dial"),
                             (self._sender_loop, "sender"), (self._heartbeat_loop, "heartbeat"),
                             (self._clipboard_loop, "clipboard")):
            if name == "clipboard" and not self.cfg.clipboard:
                continue
            t = threading.Thread(target=target, name=f"osm-{name}", daemon=True)
            t.start()
            self._threads.append(t)

        if self._discovery_enabled:
            self.discovery = Discovery(self.cfg.id, self.cfg.name, self.listen_port,
                                       self.group, self._on_discovered)
            self.discovery.start()

        log.info("%s ready on port %d (id %s, %s)", self.cfg.name, self.listen_port,
                 self.cfg.id[:8], self.os_name)

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        with self._lock:
            if self.mode == Mode.CONTROLLING:
                self._go_home(center=True, notify=False)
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

    def _dial_targets(self) -> list[tuple[str, str, int, float]]:
        """(key, host, port, delay) for every peer we should try to reach."""
        out = []
        for entry in self.cfg.peers:
            host, _, port = entry.strip().rpartition(":")
            if not host or not port.isdigit():
                host, port = entry.strip(), str(self.cfg.port)
            out.append((f"{host}:{port}", host, int(port), 0.0))
        now = time.monotonic()
        for pid, (ip, port, _name, seen) in list(self._discovered.items()):
            if now - seen > 10:
                continue
            # Both sides dial; the higher id waits a bit so usually only one link forms.
            delay = 0.0 if self.cfg.id < pid else 3.0
            out.append((f"id:{pid}", ip, port, delay))
        return out

    def _dial_loop(self) -> None:
        first_seen: dict[str, float] = {}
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
            # Only shout about it occasionally; retries are silent.
            lvl = logging.INFO if backoff >= 8 else logging.DEBUG
            log.log(lvl, "%s; retrying", why)

    def _handshake(self, sock: socket.socket, initiator: bool, addr: str, dial_key: Optional[str]) -> bool:
        try:
            conn = Connection.establish(sock, initiator=initiator, my_id=self.cfg.id,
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
        if dial_key:
            self._host_peer[dial_key] = conn.peer.id
        self._register(conn)
        return True

    def _register(self, conn: Connection) -> None:
        pid = conn.peer.id
        with self._lock:
            existing = self.conns.get(pid)
            if existing and not existing.closed:
                lower = min(self.cfg.id, pid)
                if existing.initiator_id != conn.initiator_id and existing.initiator_id == lower:
                    # Both sides keep the link started by the lower id.
                    conn.close()
                    return
                self.conns[pid] = conn
                existing.close()
            else:
                self.conns[pid] = conn
                log.info("Connected to %s (%s) at %s", conn.peer.name, conn.peer.os, conn.address)
            self._recompute_sides()
        threading.Thread(target=self._recv_loop, args=(conn,), daemon=True, name="osm-recv").start()
        claim = self._configured_side(pid, conn.peer.name)
        self._send(pid, {"t": "info", "side": claim})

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

    def _on_conn_closed(self, conn: Connection, reason: str) -> None:
        pid = conn.peer.id
        with self._lock:
            if self.conns.get(pid) is not conn:
                return  # a replaced duplicate link; the peer is still connected
            del self.conns[pid]
            self._recompute_sides()
            if not self._stop.is_set():
                log.warning("Disconnected from %s: %s", conn.peer.name, reason)
            if self.mode == Mode.CONTROLLING and self.target == pid:
                log.info("Pointer returned to this computer")
                self._go_home(center=False, notify=False)
            elif self.mode == Mode.CONTROLLED and self.controller == pid:
                self._release_injected()
                self.controller = None
                self._set_mode(Mode.LOCAL)
        # reconnect quickly
        for key, p in list(self._host_peer.items()):
            if p == pid:
                self._next_dial[key] = 0
        self._dial_backoff.clear()

    def _on_discovered(self, pid: str, name: str, ip: str, port: int) -> None:
        if pid not in self._discovered and pid not in self.conns:
            log.info("Found %s at %s", name, ip)
        self._discovered[pid] = (ip, port, name, time.monotonic())

    # -- layout -------------------------------------------------------------
    def _configured_side(self, pid: str, name: str) -> Optional[str]:
        for side, who in self.cfg.layout.items():
            if who and (who.lower() == name.lower() or who == pid):
                return side
        return None

    def side_of(self, pid: str) -> str:
        conn = self.conns.get(pid)
        name = conn.peer.name if conn else ""
        side = self._configured_side(pid, name)
        if side:
            return side
        claim = self.peer_claims.get(pid)
        if claim in geometry.OPPOSITE:
            return geometry.OPPOSITE[claim]
        return "right" if self.cfg.id < pid else "left"

    def _recompute_sides(self) -> None:
        sides: dict[str, str] = {}
        for pid in sorted(self.conns):
            side = self.side_of(pid)
            if side in sides:
                log.warning("Two computers are placed on the %s side; using one of them", side)
                continue
            sides[side] = pid
        if sides != self._sides:
            for side, pid in sides.items():
                c = self.conns.get(pid)
                if c and self._sides.get(side) != pid:
                    log.info("%s is to the %s of this screen", c.peer.name, side)
        self._sides = sides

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
    def _coalesce(batch: list[tuple]) -> list[tuple]:
        """Merge runs of mouse-move messages to the same peer into one."""
        out: list[tuple] = []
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
        while not self._stop.wait(PING_INTERVAL):
            for pid in list(self.conns):
                self._send(pid, {"t": "ping"})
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
                        log.info("Display layout changed: %s", s)
                        self.screens = s
                except Exception:
                    log.exception("reading screen layout")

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
        last_text: Optional[str] = None
        while not self._stop.wait(CLIPBOARD_POLL):
            try:
                while True:
                    try:
                        text = self._clip_in.get_nowait()
                    except queue.Empty:
                        break
                    b.set_clipboard_text(text)
                    last_text = text
                    last_seq = b.clipboard_seq()
                    log.info("Clipboard received (%d chars)", len(text))
                seq = b.clipboard_seq()
                if seq == last_seq:
                    continue
                last_seq = seq
                text = b.get_clipboard_text()
                if not text or text == last_text:
                    continue
                last_text = text
                text = text.replace("\r\n", "\n")
                size = len(text.encode("utf-8"))
                if size > self.cfg.clipboard_max_bytes:
                    log.info("Clipboard text too large to share (%d bytes)", size)
                    continue
                if self.conns:
                    log.info("Clipboard sent (%d chars)", len(text))
                    self._broadcast({"t": "clip", "text": text})
            except Exception:
                log.exception("clipboard error")
                time.sleep(1)

    # =====================================================================
    # incoming messages
    # =====================================================================
    def _handle(self, pid: str, msg: dict) -> None:
        t = msg.get("t")
        if t == "ping":
            return
        if t == "m":
            if self.mode == Mode.CONTROLLED and self.controller == pid:
                self._apply_move(float(msg["x"]), float(msg["y"]))
            return
        if t == "k":
            if self.mode == Mode.CONTROLLED and self.controller == pid:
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
            self._on_enter(pid, str(msg["side"]), float(msg["frac"]))
            return
        if t == "exit":
            with self._lock:
                if self.mode == Mode.CONTROLLED and self.controller == pid:
                    self._release_injected()
                    self.controller = None
                    self._set_mode(Mode.LOCAL)
            return
        if t in ("leave", "release"):
            with self._lock:
                if self.mode == Mode.CONTROLLING and self.target == pid:
                    if t == "leave":
                        self._exit_frac = float(msg.get("frac", self._exit_frac))
                    self._go_home(center=False, notify=False)
            return
        if t == "clip":
            if self.cfg.clipboard:
                self._clip_in.put(str(msg["text"]))
            return
        if t == "info":
            side = msg.get("side")
            with self._lock:
                if side in geometry.OPPOSITE:
                    self.peer_claims[pid] = side
                else:
                    self.peer_claims.pop(pid, None)
                self._recompute_sides()
            return
        log.debug("ignoring unknown message %r", t)

    # -- target side ---------------------------------------------------------
    def _on_enter(self, pid: str, side: str, frac: float) -> None:
        if side not in geometry.OPPOSITE:
            return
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
            self._entry_side = side
            self._wheel_rem = [0.0, 0.0]
            x, y = geometry.point_on_edge(self.screens, side, frac, inset=1)
            self._vpos = (x, y)
            self._set_mode(Mode.CONTROLLED)
        self.backend.inject_move(x, y, 0, 0)
        log.debug("controlled by %s", conn.peer.name if conn else pid)

    def _apply_move(self, dx: float, dy: float) -> None:
        dx *= self.cfg.mouse_speed
        dy *= self.cfg.mouse_speed
        x0, y0 = self._vpos
        nx, ny = x0 + dx, y0 + dy
        cx, cy = geometry.clamp(self.screens, nx, ny)
        side = self._entry_side
        beyond = {"left": nx < cx, "right": nx > cx, "top": ny < cy, "bottom": ny > cy}[side]
        if (beyond and not self._injected_buttons
                and geometry.at_edge(self.screens, cx, cy, side)):
            frac = geometry.edge_fraction(self.screens, cx, cy, side)
            with self._lock:
                if self.mode != Mode.CONTROLLED:
                    return
                pid = self.controller
                self._release_injected()
                self.controller = None
                self._set_mode(Mode.LOCAL)
            if pid:
                self._send(pid, {"t": "leave", "frac": frac})
            return
        self._vpos = (cx, cy)
        self.backend.inject_move(cx, cy, dx, dy)

    def _remap_key(self, name: str) -> str:
        if self.cfg.swap_ctrl_cmd and self._controller_os != self.os_name and \
                {self._controller_os, self.os_name} == {"windows", "macos"}:
            return swap_ctrl_meta(name)
        return name

    def _apply_key(self, name: str, down: bool) -> None:
        name = self._remap_key(name)
        if down:
            self._injected_keys.add(name)
        else:
            self._injected_keys.discard(name)
        self.backend.inject_key(name, down)

    def _apply_button(self, button: str, down: bool) -> None:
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
        # modifiers last, so e.g. Ctrl isn't released before the key it modifies
        keys = sorted(self._injected_keys, key=lambda k: k in MODIFIERS)
        for k in keys:
            try:
                self.backend.inject_key(k, False)
            except Exception:
                log.exception("releasing key")
        self._injected_keys.clear()

    # -- controller side -------------------------------------------------------
    def _switch_to(self, pid: str, side: str, x: float, y: float) -> None:
        """Hand the pointer to `pid` (called on the hook thread)."""
        with self._lock:
            if self.mode != Mode.LOCAL or pid not in self.conns:
                return
            self._exit_side = side
            self._exit_frac = geometry.edge_fraction(self.screens, x, y, side)
            self.target = pid
            self._set_mode(Mode.CONTROLLING)
            self.backend.begin_capture()
        self._send(pid, {"t": "enter", "side": geometry.OPPOSITE[side], "frac": self._exit_frac})
        if self.cfg.hide_cursor:
            self._call_later(lambda: self.backend.set_cursor_hidden(True)
                             if self.mode == Mode.CONTROLLING else None)
        c = self.conns.get(pid)
        log.debug("controlling %s", c.peer.name if c else pid)

    def _go_home(self, *, center: bool, notify: bool) -> None:
        """Take the pointer back from the target. Caller holds the lock."""
        if self.mode != Mode.CONTROLLING:
            return
        pid = self.target
        if center:
            x, y = geometry.primary_center(self.screens)
        else:
            x, y = geometry.point_on_edge(self.screens, self._exit_side, self._exit_frac, inset=3)
        self.target = None
        self._set_mode(Mode.LOCAL)
        self.backend.end_capture(x, y)
        if self.cfg.hide_cursor:
            self._call_later(lambda: self.backend.set_cursor_hidden(False)
                             if self.mode != Mode.CONTROLLING else None)
        if notify and pid:
            self._send(pid, {"t": "exit"})

    def go_home(self) -> None:
        with self._lock:
            self._go_home(center=True, notify=True)

    # =====================================================================
    # InputHandler (hook thread - keep it fast)
    # =====================================================================
    def on_mouse_move(self, x: float, y: float, dx: float, dy: float) -> bool:
        mode = self.mode
        if mode == Mode.CONTROLLING:
            if dx or dy:
                self._out.put(("send", self.target, {"t": "m", "x": dx, "y": dy}))
            return True
        if mode == Mode.CONTROLLED:
            vx, vy = self._vpos
            if abs(x - vx) + abs(y - vy) <= TAKEOVER_PX:
                return False
            self._take_back()
        if self._buttons_down or not self._sides:
            return False
        screens = self.screens
        for side, pid in self._sides.items():
            if geometry.at_edge(screens, x, y, side) and not self._in_corner(x, y, side):
                self._switch_to(pid, side, x, y)
                return True
        return False

    def _in_corner(self, x: float, y: float, side: str) -> bool:
        c = self.cfg.corner_size
        if c <= 0:
            return False
        b = geometry.bbox(self.screens)
        if side in ("left", "right"):
            return y < b.y + c or y > b.bottom - 1 - c
        return x < b.x + c or x > b.right - 1 - c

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

    def on_mouse_button(self, button: str, down: bool) -> bool:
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

    def on_key(self, name: Optional[str], down: bool) -> bool:
        controlling = self.mode == Mode.CONTROLLING
        if name is None:
            return controlling
        if down:
            self._held.add(name)
        else:
            self._held.discard(name)

        if down and controlling and self._hotkey and \
                self._hotkey <= {generic(k) for k in self._held}:
            log.info("Return hotkey pressed")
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
        return True  # remote key (or a stray release of one): never leak locally
