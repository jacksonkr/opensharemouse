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

    # screen layout: side of *this* screen -> peer name, e.g. {"right": "MacBook"}
    layout: dict[str, str] = field(default_factory=dict)

    # behaviour
    clipboard: bool = True              # share copied text
    clipboard_max_bytes: int = 8 * 1024 * 1024
    swap_ctrl_cmd: bool = True          # Ctrl on a PC acts as Cmd on a Mac (and back)
    mouse_speed: float = 1.0            # multiplier for incoming mouse movement
    scroll_speed: float = 1.0           # multiplier for incoming scrolling
    invert_scroll: bool = False         # flip incoming scroll direction
    hide_cursor: bool = True            # hide the local pointer while it's on another screen
    corner_size: int = 0                # px near screen corners that won't switch screens
    return_hotkey: str = "ctrl+alt+escape"  # always brings the pointer back home

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


def load(path: Path) -> tuple[Config, bool]:
    """Load config, creating defaults if missing. Returns (config, created)."""
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {f for f in Config.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            print(f"warning: ignoring unknown config keys: {', '.join(sorted(unknown))}",
                  file=sys.stderr)
        cfg = Config(**{k: v for k, v in data.items() if k in known})
        return cfg, False
    return Config(), True


def save(cfg: Config, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(cfg.to_json(), encoding="utf-8")
    os.replace(tmp, path)
    if sys.platform != "win32":
        os.chmod(path, 0o600)  # contains the password
