"""Configuration file handling.

Location:
  Windows: %APPDATA%\\OpenShareMouse\\config.json
  macOS:   ~/Library/Application Support/OpenShareMouse/config.json
  other:   ~/.config/opensharemouse/config.json
"""

from __future__ import annotations

import json
import os
import platform
import socket
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_PORT = 24850


def default_config_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "OpenShareMouse"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "OpenShareMouse"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "opensharemouse"


def default_name() -> str:
    name = platform.node() or socket.gethostname() or "computer"
    return name.split(".")[0]


@dataclass
class Config:
    # identity
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    name: str = field(default_factory=default_name)
    password: str = ""

    # network
    port: int = DEFAULT_PORT            # TCP; UDP discovery uses port + 1
    discovery: bool = True              # find peers on the LAN automatically
    peers: list[str] = field(default_factory=list)   # fixed "host" or "host:port"

    # Shared monitor layout, edited in the Display Manager and synced between
    # machines: {"name", "version", "by", "pos": {machine id: [x, y]}}
    layout: dict = field(default_factory=lambda: {"name": "My layout", "version": 0,
                                                  "by": "", "pos": {}})
    # Machines seen before (so the Display Manager can show them while offline):
    # {machine id: {"name", "os", "screens": [[x, y, w, h], ...]}}
    machines: dict = field(default_factory=dict)

    # switching
    prevent_corners: bool = False       # don't switch near display corners
    corner_size: int = 20               # ...within this many pixels of a corner
    switch_modifier: str = ""           # only switch while this key is held: ctrl/alt/shift/meta

    # exchange
    clipboard: bool = True              # share copied text
    clipboard_max_bytes: int = 8 * 1024 * 1024
    share_files: bool = True            # copy files in Explorer/Finder, paste on another computer
    drag_drop: bool = True              # drag files across the screen edge to another computer
    files_max_mb: int = 4096            # don't offer more than this
    files_prefetch_mb: int = 100        # smaller offers are fetched at once; bigger ones
                                        # when the pointer arrives on this computer

    # keyboard / mouse
    # (keyboard shortcut style is shared between machines: layout["shortcuts"])
    mouse_speed: float = 1.0            # multiplier for incoming mouse movement
    scroll_speed: float = 1.0           # multiplier for incoming scrolling
    invert_scroll: bool = False         # flip incoming scroll direction
    hide_cursor: bool = True            # hide the local pointer while it's on another screen

    # panic key: brings the pointer back to this computer
    panic_key: str = "escape"           # a key, or a combination like "ctrl+alt+escape"
    panic_double_press: bool = True     # require pressing it twice quickly

    # settings page (served on 127.0.0.1 only); 0 = port + 2
    ui_port: int = 0

    # "where is my pointer?": spotlight it and point every display at it
    highlight_pointer: bool = True
    highlight_shake: bool = True       # shake the mouse
    highlight_ctrl: bool = True        # tap Ctrl twice
    highlight_esc: bool = True         # press Esc twice

    # sleep: while connected, keep the computer from sleeping by itself (its
    # display may turn off; the shared mouse wakes it).  Wake-on-LAN wakes
    # computers that do sleep when the pointer is pushed toward them.
    keep_awake: bool = True
    wake_on_lan: bool = True

    # restart by itself when the program files are updated
    auto_restart_on_update: bool = True

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


# settings from older versions, dropped silently
OBSOLETE_KEYS = {"swap_ctrl_cmd", "return_hotkey"}


def load(path: Path) -> tuple[Config, bool]:
    """Load config, creating defaults if missing. Returns (config, created)."""
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {f for f in Config.__dataclass_fields__}
        unknown = set(data) - known - OBSOLETE_KEYS
        if unknown:
            print(f"warning: ignoring unknown config keys: {', '.join(sorted(unknown))}",
                  file=sys.stderr)
        cfg = Config(**{k: v for k, v in data.items() if k in known})
        if not (isinstance(cfg.layout, dict) and isinstance(cfg.layout.get("pos"), dict)):
            # pre-0.2 "side -> name" layouts are replaced by the Display Manager
            cfg.layout = Config().layout
        return cfg, False
    return Config(), True


def save(cfg: Config, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(cfg.to_json(), encoding="utf-8")
    os.replace(tmp, path)
    if sys.platform != "win32":
        os.chmod(path, 0o600)  # contains the password
