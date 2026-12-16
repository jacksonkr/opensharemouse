"""Local settings page: Display Manager and Preferences.

Served on 127.0.0.1 only.  Every API call must carry a per-run random token
(embedded in the page) and a localhost Host header, so other websites open in
the browser cannot read or change settings.
"""

from __future__ import annotations

import json
import logging
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .node import Node

log = logging.getLogger("opensharemouse.ui")


def local_ips() -> list:
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the LAN interface
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


class UIServer:
    def __init__(self, node: "Node", port: int, on_restart=None):
        self.node = node
        self.on_restart = on_restart
        self.port = port
        self.token = secrets.token_urlsafe(24)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._page = resources.files("opensharemouse").joinpath("ui.html").read_text("utf-8")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):  # quiet
                log.debug("ui: " + fmt, *args)

            def _host_ok(self) -> bool:
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
                return host in ("127.0.0.1", "localhost")

            def _reply(self, code: int, body, ctype="application/json") -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.end_headers()
                self.wfile.write(data)

            def _authed(self) -> bool:
                return self._host_ok() and secrets.compare_digest(
                    self.headers.get("X-OSM-Token", ""), server.token)

            def do_GET(self):
                if not self._host_ok():
                    return self._reply(403, {"error": "forbidden"})
                if self.path in ("/", "/index.html"):
                    page = server._page.replace("__OSM_TOKEN__", server.token)
                    return self._reply(200, page.encode(), "text/html; charset=utf-8")
                if not self._authed():
                    return self._reply(403, {"error": "forbidden"})
                if self.path == "/api/state":
                    state = server.node.ui_state()
                    state["local_ips"] = local_ips()
                    return self._reply(200, state)
                return self._reply(404, {"error": "not found"})

            def do_POST(self):
                if not self._authed():
                    return self._reply(403, {"error": "forbidden"})
                try:
                    length = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    return self._reply(400, {"error": "bad json"})
                node = server.node
                if self.path == "/api/layout":
                    node.set_layout(body.get("name", ""), body.get("pos", {}))
                    return self._reply(200, {"ok": True})
                if self.path == "/api/settings":
                    restart = node.ui_update_settings(body.get("settings", {}))
                    if "peers" in body:
                        node.ui_set_peers(body["peers"])
                    return self._reply(200, {"ok": True, "restart": restart})
                if self.path == "/api/forget":
                    node.forget_machine(str(body.get("id", "")))
                    return self._reply(200, {"ok": True})
                if self.path == "/api/restart" and server.on_restart:
                    self._reply(200, {"ok": True})
                    threading.Timer(0.3, server.on_restart).start()
                    return
                if self.path == "/api/home":
                    node.go_home()
                    return self._reply(200, {"ok": True})
                return self._reply(404, {"error": "not found"})

        try:
            self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        except OSError as e:
            log.warning("Settings page unavailable (port %d: %s)", self.port, e)
            return
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="osm-ui").start()

    def stop(self) -> None:
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
