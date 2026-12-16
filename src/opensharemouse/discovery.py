"""LAN discovery via UDP broadcast beacons.

Every couple of seconds each machine broadcasts a small JSON beacon on
UDP port (tcp_port + 1).  Machines whose group tag matches (same password) dial
each other.  Beacons contain no secrets.  If broadcasts are blocked on your
network, list the other machine's address in "peers" instead.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
from typing import Callable

log = logging.getLogger("opensharemouse.discovery")

BEACON_INTERVAL = 2.0


def _broadcast_addresses() -> list[str]:
    addrs = {"255.255.255.255"}
    # Also aim at each local /24, which helps on machines with several adapters.
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                addrs.add(ip.rsplit(".", 1)[0] + ".255")
    except OSError:
        pass
    return sorted(addrs)


class Discovery:
    def __init__(self, my_id: str, name: str, tcp_port: int, group: str,
                 on_found: Callable[[str, str, str, int], None]):
        self.my_id = my_id
        self.name = name
        self.tcp_port = tcp_port
        self.udp_port = tcp_port + 1
        self.group = group
        self.on_found = on_found
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._warned: set[str] = set()

    def start(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.bind(("", self.udp_port))
        except OSError as e:
            log.warning("LAN discovery disabled (UDP port %d: %s)", self.udp_port, e)
            s.close()
            return
        s.settimeout(1.0)
        self._sock = s
        threading.Thread(target=self._recv_loop, daemon=True, name="osm-disc-rx").start()
        threading.Thread(target=self._send_loop, daemon=True, name="osm-disc-tx").start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass

    def _send_loop(self) -> None:
        beacon = json.dumps({"app": "opensharemouse", "v": 1, "id": self.my_id,
                             "name": self.name, "port": self.tcp_port,
                             "group": self.group}).encode()
        while not self._stop.is_set():
            for addr in _broadcast_addresses():
                try:
                    assert self._sock
                    self._sock.sendto(beacon, (addr, self.udp_port))
                except OSError:
                    pass
            self._stop.wait(BEACON_INTERVAL)

    def _recv_loop(self) -> None:
        while not self._stop.is_set():
            try:
                assert self._sock
                data, (ip, _port) = self._sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                continue
            try:
                b = json.loads(data)
                if b.get("app") != "opensharemouse" or b.get("id") == self.my_id:
                    continue
                pid, name, port = str(b["id"]), str(b["name"]), int(b["port"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if b.get("group") != self.group:
                if pid not in self._warned:
                    self._warned.add(pid)
                    log.warning("Found %s at %s but it uses a different password", name, ip)
                continue
            self.on_found(pid, name, ip, port)
