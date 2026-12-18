"""Wake-on-LAN: wake a sleeping computer when the pointer heads its way.

Each computer learns the network (MAC) address of the others from its own ARP
table once they are connected, and remembers it.  Waking needs the sleeping
computer to allow it: "Wake for network access" on a Mac (System Settings >
Battery / Energy), "Wake on Magic Packet" for the network adapter on Windows.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import subprocess
import sys
from typing import Optional

log = logging.getLogger("opensharemouse.wake")

_MAC = re.compile(r"\b([0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5})\b")


def mac_for_ip(ip: str) -> Optional[str]:
    """The MAC address the ARP table has for `ip` (same network only)."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return None
    if ip.startswith("127.") or ip == "::1":
        return None
    cmd = ["arp", "-a", ip] if sys.platform == "win32" else ["/usr/sbin/arp", "-n", ip]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if ip in line.split() or f"({ip})" in line:
            m = _MAC.search(line)
            if m:
                mac = ":".join(p.zfill(2) for p in re.split("[:-]", m.group(1))).lower()
                if mac not in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
                    return mac
    return None


def magic_packet(mac: str) -> bytes:
    raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise ValueError(f"bad MAC address {mac!r}")
    return b"\xff" * 6 + raw * 16


def send_magic(mac: str, last_ip: Optional[str] = None) -> None:
    """Broadcast a Wake-on-LAN packet (and send it to the last known address)."""
    packet = magic_packet(mac)
    targets = ["255.255.255.255"]
    if last_ip:
        try:
            net = ipaddress.ip_network(last_ip + "/24", strict=False)
            targets += [str(net.broadcast_address), last_ip]
        except ValueError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for host in targets:
            for port in (9, 7):
                try:
                    s.sendto(packet, (host, port))
                except OSError:
                    pass
