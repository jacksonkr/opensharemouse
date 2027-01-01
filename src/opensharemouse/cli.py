"""Entry point: runs OpenShareMouse as an app (tray / menu bar icon) or from a terminal."""

from __future__ import annotations

import argparse
import getpass
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

from . import __version__
from . import config as cfgmod

log = logging.getLogger("opensharemouse")

UPDATE_CHECK = 2.0  # seconds between checks for updated program files


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="opensharemouse",
        description="Share one mouse, keyboard and clipboard between computers on your network.",
        epilog="First time on each computer:\n"
               "  opensharemouse --password 'correct horse' --install\n"
               "That saves the password, adds OpenShareMouse to the Start Menu / Applications,\n"
               "starts it at login and launches it. Everything else is in the settings page.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", type=Path, help="config file (default: per-user app data folder)")
    p.add_argument("--name", help="this computer's name as shown to others")
    p.add_argument("--password", help="shared password (must match on every computer)")
    p.add_argument("--peer", action="append", default=None, metavar="HOST[:PORT]",
                   help="address of another computer (repeatable); not needed when LAN "
                        "discovery works")
    p.add_argument("--ui", action="store_true",
                   help="open the Display Manager / settings page in the browser")
    p.add_argument("--port", type=int, help=f"TCP port (default {cfgmod.DEFAULT_PORT}; "
                                            "UDP discovery uses PORT+1)")
    p.add_argument("--no-discovery", action="store_true", help="don't search the LAN")
    p.add_argument("--no-clipboard", action="store_true", help="don't share the clipboard")
    p.add_argument("--save", action="store_true", help="write the given options to the config file")
    p.add_argument("--show-config", action="store_true", help="print config path and contents, then exit")
    p.add_argument("--install", action="store_true",
                   help="add OpenShareMouse to the Start Menu / Applications, start it at login, "
                        "and launch it")
    p.add_argument("--no-login-start", action="store_true", help="with --install: don't start at login")
    p.add_argument("--uninstall", action="store_true", help="remove what --install added")
    p.add_argument("--no-tray", action="store_true", help="no tray / menu bar icon (console only)")
    p.add_argument("--backend", default="auto", choices=["auto", "windows", "macos", "dummy"],
                   help=argparse.SUPPRESS)
    # macOS: exit 0 if this program has both permissions (asked from a new
    # process while the running one waits, since its own answer can go stale)
    p.add_argument("--check-permissions", action="store_true", help=argparse.SUPPRESS)
    # macOS: set on the restart that follows a permission being switched on
    p.add_argument("--after-permission-restart", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _setup_logging(verbose: bool, log_file: Path) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")
    if sys.stderr is not None:  # not under pythonw
        h = logging.StreamHandler()
        h.setFormatter(fmt)
        root.addHandler(h)
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=2,
                                                  encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        root.addHandler(fh)
    except OSError:
        pass


# a packaged app (PyInstaller / py2app / MSIX): the store or installer updates it
FROZEN = bool(getattr(sys, "frozen", False))


def _code_signature() -> tuple:
    pkg = Path(__file__).resolve().parent
    out = []
    for p in pkg.rglob("*"):
        if p.suffix in (".py", ".html") and "__pycache__" not in p.parts:
            try:
                out.append((str(p.relative_to(pkg)), p.stat().st_mtime_ns))
            except OSError:
                pass
    return tuple(sorted(out))


def _relaunch_args(args: argparse.Namespace, path: Path) -> list:
    """Settings live in the config file, so a restart only needs to know where it is."""
    if FROZEN:
        out = [sys.executable, "--config", str(path)]
    else:
        out = [sys.executable, "-m", "opensharemouse", "--config", str(path)]
    if args.verbose:
        out.append("-v")
    if args.no_tray:
        out.append("--no-tray")
    if args.backend != "auto":
        out += ["--backend", args.backend]
    return out


def _relaunch(argv: list) -> None:
    log.info("Restarting")
    logging.shutdown()
    if sys.platform == "win32":
        subprocess.Popen(argv, close_fds=True)
    elif sys.platform == "darwin":
        # a fresh process (same program, so the same macOS permissions): one
        # that replaced itself with exec() never gets its menu bar icon placed
        subprocess.Popen(argv, close_fds=True, start_new_session=True)
    else:
        os.execv(argv[0], argv)


def _existing_instance(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def _setup_in_browser(cfg) -> bool:
    """First run without a terminal: ask for the name and password on a local
    web page.  Returns False if it couldn't be shown or was abandoned."""
    from .setup_page import SetupServer
    port = cfg.ui_port or cfg.port + 2

    def done(name: str, password: str) -> None:
        if name:
            cfg.name = name
        cfg.password = password

    setup = SetupServer(port, cfg.name, sys.platform == "darwin", done,
                        next_url=f"http://127.0.0.1:{port}/")
    if not setup.start():
        from .shell import notify_user
        notify_user("OpenShareMouse can't start",
                    f"Port {port} is in use, so its setup page can't be shown.")
        return False
    log.info("First run: set up at %s", setup.url)
    webbrowser.open(setup.url)
    try:
        while not setup.done.wait(0.5):
            pass
    except KeyboardInterrupt:
        setup.stop()
        return False
    setup.stop()
    log.info("Set up as %s", cfg.name)
    return True


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.check_permissions:
        if sys.platform != "darwin":
            return 0
        from .platform.macos import permissions_granted
        return 0 if permissions_granted() else 1
    path = (args.config or (cfgmod.default_config_dir() / "config.json")).resolve()
    _setup_logging(args.verbose, path.parent / "opensharemouse.log")

    if args.uninstall:
        from .installer import uninstall
        for line in uninstall() or ["Nothing to remove"]:
            print("Removed:", line)
        return 0

    cfg, created = cfgmod.load(path)
    if args.name:
        cfg.name = args.name
    if args.password:
        cfg.password = args.password
    if args.peer is not None:
        cfg.peers = args.peer
    if args.port:
        cfg.port = args.port
    if args.no_discovery:
        cfg.discovery = False
    if args.no_clipboard:
        cfg.clipboard = False

    if args.show_config:
        print(path)
        print(cfg.to_json())
        return 0

    if not cfg.password:
        if sys.stdin is not None and sys.stdin.isatty():
            print("Choose a password. Use the same one on every computer you want to link.")
            pw = getpass.getpass("Password: ")
            if not pw or pw != getpass.getpass("Again: "):
                print("Passwords empty or did not match.", file=sys.stderr)
                return 2
            cfg.password = pw
            args.save = True
        else:
            # no terminal (opened from Finder / the Start Menu): set up in the browser
            if not _setup_in_browser(cfg):
                return 2
            args.save = True

    if args.save or created or args.install:
        cfgmod.save(cfg, path)
        log.info("Saved settings to %s", path)
    marker = path.parent / "login-item-added"
    if FROZEN and not marker.exists() and not args.no_login_start and not args.install:
        # first run of the packaged app: start it at login from now on (once:
        # if the user removes it later, it stays removed)
        try:
            from .installer import install_packaged
            for line in install_packaged(path):
                log.info(line)
            marker.write_text("1")
        except Exception:
            log.exception("could not add starting at login")

    ui_port = cfg.ui_port or cfg.port + 2
    ui_url = f"http://127.0.0.1:{ui_port}/"

    if args.install:
        from .installer import install
        for line in install(path, start_at_login=not args.no_login_start):
            print(line)
        if _existing_instance(ui_url):
            print("OpenShareMouse is already running; restart it from its tray / menu bar menu "
                  "to switch to the installed app.")
            return 0
        print("Starting OpenShareMouse…")
        if sys.platform == "darwin":
            from .installer import _mac_paths
            subprocess.Popen(["/usr/bin/open", "-a", str(_mac_paths()[0])])
        else:
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            exe = str(pythonw if pythonw.exists() else sys.executable)
            flags = getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen([exe, "-m", "opensharemouse", "--config", str(path), "--ui"],
                             creationflags=flags, close_fds=True)
        return 0

    from .node import Node, PortInUse
    from .platform import create_backend
    from .shell import create_shell, notify_user
    from .ui import UIServer

    save_lock = threading.Lock()

    def save_config() -> None:
        with save_lock:
            cfgmod.save(cfg, path)

    done = threading.Event()
    restart = threading.Event()

    def request_restart() -> None:
        restart.set()
        done.set()

    try:
        backend = create_backend(args.backend)
        node = Node(cfg, backend, save_config=save_config)
        node.start()
        node.resume_after_restart(path.parent / "resume.json")
    except PortInUse:
        if _existing_instance(ui_url):
            log.info("OpenShareMouse is already running; opening its settings page")
            webbrowser.open(ui_url)
            return 0
        notify_user("OpenShareMouse can't start",
                    f"TCP port {cfg.port} is in use by another program.")
        return 1
    except RuntimeError as e:
        log.error("%s", e)
        notify_user("OpenShareMouse can't start", str(e))
        return 1

    ui = UIServer(node, ui_port, on_restart=request_restart)
    ui.start()
    log.info("Display Manager & settings: %s", ui.url)
    if args.ui:
        webbrowser.open(ui.url)
    panic = cfg.panic_key.upper() + (" twice" if cfg.panic_double_press else "")
    log.info("Panic key: press %s to bring the pointer back to this computer", panic)

    # restart automatically when the program files change (e.g. after an update)
    def watch_updates() -> None:
        sig = _code_signature()
        pending = None
        while not done.wait(UPDATE_CHECK):
            now = _code_signature()
            if now == sig:
                pending = None
                continue
            if now != pending:      # still being written; wait until it settles
                pending = now
                continue
            if cfg.auto_restart_on_update:
                log.info("OpenShareMouse was updated")
                request_restart()
                return
            sig = now

    if not FROZEN:      # running from source: pick up edits / git pulls
        threading.Thread(target=watch_updates, daemon=True, name="osm-update").start()

    def status() -> tuple:
        names = [c.peer.name for c in list(node.conns.values())]
        if names:
            text = "OpenShareMouse – connected to " + ", ".join(sorted(names))
            state = "connected"
        else:
            text = "OpenShareMouse – looking for other computers…"
            state = "connecting"
        extra = node.transfer_text()
        if extra:
            text += "\n" + extra
        return state, text

    shell = create_shell("none" if args.no_tray else "auto", path.parent / "icons",
                         status=status, open_ui=lambda: webbrowser.open(ui.url),
                         go_home=node.go_home, restart=request_restart, quit=done.set)

    def _quit(*_):
        done.set()

    signal.signal(signal.SIGINT, _quit)
    signal.signal(signal.SIGTERM, _quit)
    if sys.stderr is not None:
        log.info("Running. Press Ctrl+C here to quit.")
    try:
        shell.run(done)
    finally:
        log.info("Shutting down")
        ui.stop()
        node.stop(resume_file=path.parent / "resume.json" if restart.is_set() else None)
    if restart.is_set():
        _relaunch(_relaunch_args(args, path))
    return 0
