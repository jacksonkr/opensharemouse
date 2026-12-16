# OpenShareMouse

Free, open-source sharing of one mouse, keyboard and clipboard between Windows
and macOS computers on the same network. Move the pointer off the edge of one
screen and it appears on the other computer; type, click, scroll and copy/paste
text as if it were one machine.

> Status: **0.2 – early**. Mouse, keyboard and text clipboard work. File
> copy/paste and drag & drop between computers are next on the roadmap.

## Features

- **Display Manager**: every computer's monitors on one canvas; drag them to match your desk.
  The pointer crosses only where displays touch. The layout is shared, so you can edit it on any computer.
- Pointer moves seamlessly across screen edges, including between more than two computers
- Keyboard follows the pointer. Shortcut style setting: **System / OS defaults** (each computer keeps its own shortcuts), **All Windows** (Ctrl+C everywhere) or **All macOS** (Cmd+C everywhere)
- Text clipboard shared automatically (copy on one, paste on the other)
- Automatic discovery on the local network, or fixed IP addresses
- Every computer can control every other: just use whichever mouse is at hand
- Encrypted link (AES-256-GCM, key derived from a shared password)
- Robust connection handling:
  - heartbeats detect a dead link within a few seconds
  - automatic reconnect with backoff
  - if the link drops while you're on the other screen, your pointer comes home immediately
  - keys/buttons held on the remote side are released, so nothing gets "stuck"
  - panic key: press **Esc twice** to bring the pointer back

## Install

Requires Python 3.9+ on each computer (the one built into macOS works).

### Windows

```powershell
git clone https://github.com/<you>/opensharemouse
cd opensharemouse
python -m venv .venv
.venv\Scripts\pip install -e .
```

The first time it runs, Windows Firewall asks whether Python may accept
connections: allow it on **Private networks**.

To control windows that run as administrator (Task Manager, installers, etc.),
OpenShareMouse itself must run as administrator; Windows blocks that otherwise.

### macOS

```bash
git clone https://github.com/<you>/opensharemouse
cd opensharemouse
python3 -m venv .venv
.venv/bin/pip install -e .
```

macOS needs two permissions for the app you start it from (Terminal, iTerm, …):

1. **System Settings → Privacy & Security → Accessibility** – enable Terminal
2. **System Settings → Privacy & Security → Input Monitoring** – enable Terminal

Quit and reopen Terminal after granting them. Also allow incoming connections
if the macOS firewall asks.

## Run

Pick a password and use the **same one on every computer**:

```bash
opensharemouse --password "pick-something" --save --ui
```

`--save` stores the settings, so next time just run `opensharemouse` (add
`--ui` to open the settings page). The computers find each other on the local
network; the log shows when they connect.

Then arrange the displays: `--ui` opens the **Display Manager** in your
browser (also at `http://127.0.0.1:24852/` while OpenShareMouse runs). Drag a
computer's group of displays to where it sits on your desk, then press **OK**.
Edges snap together; the pointer only crosses where displays touch. The layout
is shared with all connected computers.

**Settings** (bottom left of the Display Manager) has the preferences:
switching (corners, require a key to switch), clipboard, keyboard shortcut style,
password and ports, fixed IP addresses, panic key, scroll/pointer speed.

If the computers don't find each other (some routers block broadcasts), add the
other computer's IP address under **Settings → Clients**, or:

```bash
opensharemouse --peer 192.168.1.20
```

## Configuration file

`opensharemouse --show-config` prints its location and contents. Everything in
it can be changed from the settings page; the Display Manager layout is stored
there too.

## How it works

Each computer runs the same program. When your pointer touches an edge where
another computer's display touches it in the shared layout, the local pointer is parked and hidden, and from then on relative
mouse movement, clicks, wheel and keys are captured (and swallowed locally) and
sent to the neighbour, which injects them as if they came from a local device.
The receiving computer owns its pointer: when it walks off one of its edges it
hands the pointer back, or on to the next computer in the layout.

- Windows: low-level keyboard/mouse hooks (`SetWindowsHookEx`) and `SendInput`, via ctypes.
- macOS: a CoreGraphics event tap and `CGEventPost`, via pyobjc.
- Keys are sent as physical-position names (US layout), so each computer's own
  keyboard layout applies.
- Network: TCP with length-prefixed frames; a handshake mixes random nonces from
  both sides into per-direction AES-GCM keys derived (scrypt + HKDF) from the
  password. Wrong password = no connection.

## Development

```bash
pip install -e ".[dev]"
pytest
```

The tests run two complete nodes over real TCP on localhost with a fake input
backend, so they never touch your real mouse or keyboard.

## Roadmap

- [x] Mouse and keyboard sharing, Windows ⇄ macOS
- [x] Text clipboard
- [x] Display Manager with shared layout and settings page
- [ ] Copy/paste files between computers
- [ ] Drag & drop files across screens
- [ ] Tray / menu bar app and installers
- [ ] Linux

## License

MIT
