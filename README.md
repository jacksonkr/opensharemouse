# OpenShareMouse

Free, open-source sharing of one mouse, keyboard and clipboard between Windows
and macOS computers on the same network. Move the pointer off the edge of one
screen and it appears on the other computer; type, click, scroll and copy/paste
text as if it were one machine.

> Status: **0.1 – early**. Mouse, keyboard and text clipboard work. File
> copy/paste and drag & drop between computers are next on the roadmap.

## Features

- Pointer moves seamlessly across screen edges (multi-monitor aware)
- Keyboard follows the pointer, including shortcuts; Ctrl ⇄ Cmd swap between PC and Mac (on by default)
- Text clipboard shared automatically (copy on one, paste on the other)
- Automatic discovery on the local network, or fixed IP addresses
- Every computer can control every other: just use whichever mouse is at hand
- Encrypted link (AES-256-GCM, key derived from a shared password)
- Robust connection handling:
  - heartbeats detect a dead link within a few seconds
  - automatic reconnect with backoff
  - if the link drops while you're on the other screen, your pointer comes home immediately
  - keys/buttons held on the remote side are released, so nothing gets "stuck"
  - emergency hotkey **Ctrl+Alt+Esc** always brings the pointer back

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

Pick a password and use the **same one on every computer**. Tell each machine
where the other one sits (only one side has to; the other mirrors it).

On the PC (Mac is to the right of the PC's screens):

```powershell
.venv\Scripts\opensharemouse --password "pick-something" --layout right=MacBook --save
```

On the Mac:

```bash
.venv/bin/opensharemouse --password "pick-something" --save
```

`--save` stores the settings, so next time just run `opensharemouse`. Names
are the computers' host names (shown in the log on startup; change with
`--name`). The log shows when the computers find and connect to each other.

If they don't find each other (some routers/networks block broadcasts), give
one side the other's IP address:

```bash
opensharemouse --peer 192.168.1.20
```

## Configuration

`opensharemouse --show-config` prints the config file location and contents:

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | host name | How this computer is shown to others |
| `password` | | Shared secret; must match everywhere |
| `port` | 24850 | TCP port (LAN discovery uses UDP 24851) |
| `discovery` | true | Find other computers automatically |
| `peers` | [] | Fixed addresses, `"host"` or `"host:port"` |
| `layout` | {} | Side of this screen → computer name, e.g. `{"right": "MacBook"}` |
| `clipboard` | true | Share copied text |
| `swap_ctrl_cmd` | true | Ctrl on a PC acts as Cmd on a Mac and vice versa |
| `mouse_speed` | 1.0 | Multiplier for pointer movement arriving from another computer |
| `scroll_speed` | 1.0 | Multiplier for incoming scrolling |
| `invert_scroll` | false | Flip incoming scroll direction |
| `hide_cursor` | true | Hide this computer's pointer while it's on another screen |
| `corner_size` | 0 | Pixels near screen corners that don't switch screens |
| `return_hotkey` | ctrl+alt+escape | Brings the pointer back to this computer |

Valid layout sides: `left`, `right`, `top`, `bottom`.

## How it works

Each computer runs the same program. When your pointer touches an edge that has
a neighbour, the local pointer is parked and hidden, and from then on relative
mouse movement, clicks, wheel and keys are captured (and swallowed locally) and
sent to the neighbour, which injects them as if they came from a local device.
The receiving computer owns its pointer: when it walks back off the edge it
entered from, it hands control back.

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
- [ ] Copy/paste files between computers
- [ ] Drag & drop files across screens
- [ ] Tray / menu bar app and installers
- [ ] Linux

## License

MIT
