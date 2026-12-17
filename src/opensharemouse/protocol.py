"""Wire protocol: length-prefixed frames over TCP.

Handshake (plaintext):  each side sends a JSON *hello* frame
    {"app": "opensharemouse", "proto": 1, "id", "name", "os", "nonce"}
Then every frame is AES-GCM encrypted JSON.  The first encrypted frame on each
side is {"t": "auth", "transcript": sha256(hello_i || hello_r)} which proves
both sides know the password and saw the same hellos.

After that, messages are small dicts with a "t" (type) key -- see node.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import struct
import threading
import time
from dataclasses import dataclass

from .crypto import AuthError, SessionCipher, session_ciphers

PROTO_VERSION = 3
APP = "opensharemouse"
MAX_FRAME = 64 * 1024 * 1024
HANDSHAKE_TIMEOUT = 5.0
# If nothing at all arrives for this long the link is considered dead.
# Peers send a ping every second, so this only trips on a real outage.
IDLE_TIMEOUT = 6.0


class ProtocolError(Exception):
    pass


@dataclass
class PeerHello:
    id: str
    name: str
    os: str
    nonce: bytes
    purpose: str = "main"      # "main" link, or "files" for a file transfer


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed by peer")
        buf += chunk
    return bytes(buf)


def _read_frame(sock: socket.socket) -> bytes:
    (length,) = struct.unpack(">I", _recv_exact(sock, 4))
    if length > MAX_FRAME:
        raise ProtocolError(f"frame too large ({length} bytes)")
    return _recv_exact(sock, length)


def _write_frame(sock: socket.socket, payload: bytes) -> None:
    sock.sendall(struct.pack(">I", len(payload)) + payload)


def tune_socket(sock: socket.socket) -> None:
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return  # e.g. a Unix socketpair in tests
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    # Aggressive OS-level keepalive where supported (belt and braces; the
    # application heartbeat is what we actually rely on).
    for opt, val in (("TCP_KEEPIDLE", 5), ("TCP_KEEPALIVE", 5), ("TCP_KEEPINTVL", 2),
                     ("TCP_KEEPCNT", 3)):
        if hasattr(socket, opt):
            try:
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)
            except OSError:
                pass
    if hasattr(socket, "SIO_KEEPALIVE_VALS"):  # Windows
        try:
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 5000, 2000))
        except OSError:
            pass


class Connection:
    """An authenticated, encrypted link to one peer. Thread-safe send()."""

    def __init__(self, sock: socket.socket, peer: PeerHello, initiator_id: str,
                 tx: SessionCipher, rx: SessionCipher, address: str):
        self.sock = sock
        self.peer = peer
        self.initiator_id = initiator_id
        self.address = address
        self._tx = tx
        self._rx = rx
        self._send_lock = threading.Lock()
        self._closed = threading.Event()
        self.last_recv = time.monotonic()
        self.created = time.monotonic()

    # -- handshake ---------------------------------------------------------
    @classmethod
    def establish(cls, sock: socket.socket, *, initiator: bool, my_id: str, my_name: str,
                  my_os: str, psk: bytes, address: str,
                  purpose: str = "main") -> "Connection":
        tune_socket(sock)
        sock.settimeout(HANDSHAKE_TIMEOUT)
        my_nonce = os.urandom(16)
        hello = json.dumps({
            "app": APP, "proto": PROTO_VERSION, "id": my_id, "name": my_name,
            "os": my_os, "nonce": my_nonce.hex(), "purpose": purpose,
        }).encode()

        if initiator:
            _write_frame(sock, hello)
            peer_raw = _read_frame(sock)
        else:
            peer_raw = _read_frame(sock)
            _write_frame(sock, hello)

        try:
            ph = json.loads(peer_raw)
        except ValueError as e:
            raise ProtocolError("peer did not send a valid hello") from e
        if not isinstance(ph, dict) or ph.get("app") != APP:
            raise ProtocolError("peer is not OpenShareMouse")
        if ph.get("proto") != PROTO_VERSION:
            raise ProtocolError(f"protocol version mismatch (peer {ph.get('proto')}, "
                                f"us {PROTO_VERSION}); update both machines")
        peer = PeerHello(id=str(ph["id"]), name=str(ph["name"]), os=str(ph["os"]),
                         nonce=bytes.fromhex(ph["nonce"]),
                         purpose=str(ph.get("purpose", "main")))
        if peer.id == my_id:
            raise ProtocolError("connected to ourselves")

        if initiator:
            nonce_i, nonce_r, transcript = my_nonce, peer.nonce, hello + peer_raw
        else:
            nonce_i, nonce_r, transcript = peer.nonce, my_nonce, peer_raw + hello
        tx, rx = session_ciphers(psk, nonce_i, nonce_r, initiator)
        digest = hashlib.sha256(transcript).hexdigest()

        conn = cls(sock, peer, my_id if initiator else peer.id, tx, rx, address)
        conn.send({"t": "auth", "transcript": digest})
        try:
            msg = conn.recv()
        except AuthError as e:
            raise AuthError("authentication failed -- do both machines use the same password?") from e
        if msg.get("t") != "auth" or msg.get("transcript") != digest:
            raise AuthError("handshake transcript mismatch")
        sock.settimeout(IDLE_TIMEOUT)
        return conn

    # -- I/O ---------------------------------------------------------------
    def send(self, msg: dict) -> None:
        data = json.dumps(msg, separators=(",", ":")).encode()
        with self._send_lock:
            if self._closed.is_set():
                raise ConnectionError("connection closed")
            _write_frame(self.sock, self._tx.encrypt(data))

    def recv(self) -> dict:
        msg = json.loads(self.recv_raw())
        if not isinstance(msg, dict):
            raise ProtocolError("bad message")
        return msg

    def send_raw(self, data: bytes) -> None:
        """Send bytes as they are (file contents); the reader must expect them."""
        with self._send_lock:
            if self._closed.is_set():
                raise ConnectionError("connection closed")
            _write_frame(self.sock, self._tx.encrypt(data))

    def recv_raw(self) -> bytes:
        data = self._rx.decrypt(_read_frame(self.sock))
        self.last_recv = time.monotonic()
        return data

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    @property
    def closed(self) -> bool:
        return self._closed.is_set()
