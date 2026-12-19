"""First run without a terminal (e.g. the packaged app opened from Finder or the
Start Menu): a one-page setup in the browser asks for this computer's name and
the shared password, saves them, and then OpenShareMouse starts for real.

Served on 127.0.0.1 only, with the same protections as the settings page: a
per-run random token and a localhost Host header.
"""

from __future__ import annotations

import html
import json
import logging
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

log = logging.getLogger("opensharemouse.setup")

MIN_PASSWORD = 6

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Set up OpenShareMouse</title>
<style>
  body { font: 15px/1.5 -apple-system, "Segoe UI", sans-serif; background: #f4f5f7; color: #222;
         display: flex; justify-content: center; padding: 48px 16px; margin: 0; }
  main { background: #fff; border-radius: 10px; box-shadow: 0 1px 4px rgba(0,0,0,.12);
         padding: 28px 32px; max-width: 460px; width: 100%; }
  h1 { font-size: 22px; margin: 0 0 6px; }
  p { margin: 6px 0 16px; color: #555; }
  label { display: block; font-weight: 600; margin: 14px 0 4px; }
  input { width: 100%; box-sizing: border-box; padding: 8px 10px; font: inherit;
          border: 1px solid #c8ccd2; border-radius: 6px; }
  button { margin-top: 20px; width: 100%; padding: 10px; font: inherit; font-weight: 600;
           background: #2563eb; color: #fff; border: 0; border-radius: 6px; cursor: pointer; }
  button:disabled { background: #93a8d8; cursor: default; }
  .err { color: #b91c1c; min-height: 1.5em; margin-top: 10px; }
  .note { font-size: 13px; color: #666; margin-top: 18px; }
  .done { text-align: center; }
</style></head>
<body><main id="main">
  <h1>Welcome to OpenShareMouse</h1>
  <p>Share one mouse and keyboard between your computers. Set up each computer
     with the <b>same password</b>; they find each other on your network.</p>
  <form id="f" autocomplete="off">
    <label for="name">This computer's name</label>
    <input id="name" value="__NAME__" maxlength="64" required>
    <label for="pw">Shared password</label>
    <input id="pw" type="password" autocomplete="new-password" minlength="__MIN__" required>
    <label for="pw2">Password again</label>
    <input id="pw2" type="password" autocomplete="new-password" required>
    <div class="err" id="err"></div>
    <button id="go">Start OpenShareMouse</button>
  </form>
  <div class="note">__NOTE__</div>
</main>
<script>
const TOKEN = "__TOKEN__";
document.getElementById("f").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = document.getElementById("err");
  const name = document.getElementById("name").value.trim();
  const pw = document.getElementById("pw").value, pw2 = document.getElementById("pw2").value;
  if (pw.length < __MIN__) { err.textContent = "Use at least __MIN__ characters."; return; }
  if (pw !== pw2) { err.textContent = "The two passwords don't match."; return; }
  document.getElementById("go").disabled = true;
  try {
    const r = await fetch("/api/setup", { method: "POST",
      headers: { "Content-Type": "application/json", "X-OSM-Token": TOKEN },
      body: JSON.stringify({ name, password: pw }) });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || "failed");
    document.getElementById("main").innerHTML =
      '<div class="done"><h1>All set</h1><p>OpenShareMouse is starting. Its settings ' +
      'and Display Manager open in a moment; you can close this tab.</p></div>';
    setTimeout(() => { location.href = j.next; }, 2500);
  } catch (x) {
    err.textContent = "Could not save: " + x.message;
    document.getElementById("go").disabled = false;
  }
});
</script></body></html>
"""

MAC_NOTE = ("Next, macOS asks you to allow OpenShareMouse under Privacy &amp; Security: "
            "<b>Accessibility</b> and <b>Input Monitoring</b>. It carries on by itself "
            "once both are on.")
WIN_NOTE = ("Windows may ask whether OpenShareMouse can use your network: allow it on "
            "private networks so your computers can find each other.")


class SetupServer:
    """Serves the setup page until it is filled in; then calls on_done(name, password)."""

    def __init__(self, port: int, default_name: str, is_mac: bool,
                 on_done: Callable[[str, str], None], next_url: str):
        self.port = port
        self.token = secrets.token_urlsafe(24)
        self.on_done = on_done
        self.next_url = next_url
        self._page = (PAGE.replace("__NAME__", html.escape(default_name, quote=True))
                      .replace("__MIN__", str(MIN_PASSWORD))
                      .replace("__NOTE__", MAC_NOTE if is_mac else WIN_NOTE)
                      .replace("__TOKEN__", self.token))
        self._httpd: Optional[ThreadingHTTPServer] = None
        self.done = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> bool:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                log.debug("setup: " + fmt, *args)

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

            def do_GET(self):
                if not self._host_ok():
                    return self._reply(403, {"error": "forbidden"})
                if self.path in ("/", "/index.html"):
                    return self._reply(200, server._page.encode(), "text/html; charset=utf-8")
                return self._reply(404, {"error": "not found"})

            def do_POST(self):
                if not (self._host_ok() and secrets.compare_digest(
                        self.headers.get("X-OSM-Token", ""), server.token)):
                    return self._reply(403, {"error": "forbidden"})
                if self.path != "/api/setup" or server.done.is_set():
                    return self._reply(404, {"error": "not found"})
                try:
                    length = min(int(self.headers.get("Content-Length", 0)), 10_000)
                    body = json.loads(self.rfile.read(length) or b"{}")
                    name = str(body.get("name", "")).strip()[:64]
                    password = str(body.get("password", ""))
                except (ValueError, AttributeError):
                    return self._reply(400, {"error": "bad request"})
                if len(password) < MIN_PASSWORD:
                    return self._reply(400, {"error": f"use at least {MIN_PASSWORD} characters"})
                try:
                    server.on_done(name, password)
                except Exception as e:
                    log.exception("saving the setup")
                    return self._reply(500, {"error": str(e)})
                self._reply(200, {"ok": True, "next": server.next_url})
                server.done.set()

        try:
            self._httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        except OSError as e:
            log.warning("Setup page unavailable (port %d: %s)", self.port, e)
            return False
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="osm-setup").start()
        return True

    def stop(self) -> None:
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
