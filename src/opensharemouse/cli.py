"""Command line entry point."""

from __future__ import annotations

import argparse
import getpass
import logging
import signal
import sys
import threading
from pathlib import Path

from . import __version__
from . import config as cfgmod


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="opensharemouse",
        description="Share one mouse, keyboard and clipboard between computers on your network.",
        epilog="Example:\n"
               "  opensharemouse --password 'correct horse' --save --ui\n"
               "Run it on every computer with the same password, then arrange the\n"
               "displays in the Display Manager that --ui opens in your browser.",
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
    p.add_argument("--backend", default="auto", choices=["auto", "windows", "macos", "dummy"],
                   help=argparse.SUPPRESS)
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    log = logging.getLogger("opensharemouse")

    path = args.config or (cfgmod.default_config_dir() / "config.json")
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
        if sys.stdin.isatty():
            print("Choose a password. Use the same one on every computer you want to link.")
            pw = getpass.getpass("Password: ")
            if not pw or pw != getpass.getpass("Again: "):
                print("Passwords empty or did not match.", file=sys.stderr)
                return 2
            cfg.password = pw
            args.save = True
        else:
            print("No password set. Run once with --password ... --save", file=sys.stderr)
            return 2

    if args.save or created:
        cfgmod.save(cfg, path)
        log.info("Saved settings to %s", path)

    from .node import Node
    from .platform import create_backend

    from .ui import UIServer

    save_lock = threading.Lock()

    def save_config() -> None:
        with save_lock:
            cfgmod.save(cfg, path)

    backend = create_backend(args.backend)
    node = Node(cfg, backend, save_config=save_config)
    try:
        node.start()
    except RuntimeError as e:
        log.error("%s", e)
        return 1

    ui = UIServer(node, cfg.ui_port or node.listen_port + 2)
    ui.start()
    log.info("Display Manager & settings: %s", ui.url)
    if args.ui:
        import webbrowser
        webbrowser.open(ui.url)
    panic = cfg.panic_key.upper() + (" twice" if cfg.panic_double_press else "")
    log.info("Panic key: press %s to bring the pointer back to this computer", panic)
    log.info("Running. Press Ctrl+C here to quit.")

    done = threading.Event()

    def _quit(*_):
        done.set()

    signal.signal(signal.SIGINT, _quit)
    signal.signal(signal.SIGTERM, _quit)
    try:
        while not done.wait(0.5):
            pass
    finally:
        log.info("Shutting down")
        ui.stop()
        node.stop()
    return 0
