# OpenShareMouse

Free, open-source sharing of one mouse, keyboard and clipboard between Windows
and macOS computers on the same network. Move the pointer off the edge of one
screen and it appears on the other computer; type, click, scroll and copy/paste
text as if it were one machine.

**Inspired by [ShareMouse](https://www.sharemouse.com/).** OpenShareMouse is an
independent, free and open-source project modeled on ShareMouse's way of
working: the shared Display Manager, the settings layout and the switching
behavior. It is not affiliated with, endorsed by, or sponsored by ShareMouse or
its developers. If you need a supported commercial product, check out
ShareMouse.

> Status: **0.6 – early**. Mouse, keyboard, clipboard (text, formatting,
> images), file copy/paste and drag & drop work.

## Features

- **Display Manager**: every computer's monitors on one canvas; drag them to match your desk.
  The pointer crosses only where displays touch. The layout is shared, so you can edit it on any computer.
- Pointer moves seamlessly across screen edges, including between more than two computers
- Keyboard follows the pointer. Shortcut style setting:
  - **System / OS defaults**: each computer keeps its own shortcuts and modifier keys keep their
    position. With a PC keyboard on a Mac, Alt is Cmd and Win/Start is Option (Alt+C copies);
    with a Mac keyboard on a PC, Cmd is Alt and Option is Win
  - **All Windows**: Ctrl+C everywhere
  - **All macOS**: Cmd+C everywhere
- Status icon in the Windows tray / macOS menu bar: green check when connected, radio waves while
  connecting; its menu opens the Display Manager, brings the pointer home, restarts or quits
- **Find the pointer**: shake the mouse, press Ctrl twice or Esc twice, and the pointer gets a
  spotlight for a second while every display on every computer shows an arrow pointing to it
  (on by default)
- Optional: jump the pointer across gaps between displays in the direction it's moving, and wrap
  it around left/right and top/bottom (off by default)
- Clipboard shared automatically: text, formatting (HTML/RTF) and images
- Copy files and folders in Explorer or Finder, paste them on the other computer
- Drag files and folders across the screen edge and drop them on the other computer.
  Drops copy by default; the usual keys of the computer you drop on pick another
  action: Windows Shift moves, Ctrl+Shift or Alt makes a shortcut; Mac Cmd moves,
  Option+Cmd makes an alias. A move puts the originals in the Recycle Bin / Trash.
  Changed your mind mid-drag? Carry it back across the edge and drop it at home.
- Sleep and lock screens: the shared mouse wakes a computer's display, connected computers
  don't fall asleep by themselves, Wake-on-LAN wakes ones that did, and you can type a Mac's
  lock-screen password with the shared keyboard
- Automatic discovery on the local network, or fixed IP addresses
- Every computer can control every other: just use whichever mouse is at hand
- Smooth scrolling: a PC wheel scrolls the Mac smoothly, about 48 pixels a notch
  (adjustable with the scroll speed setting)
- Updates and restarts don't lose your place: the pointer waits for a restarting
  computer and goes back to it
- Encrypted link (AES-256-GCM, key derived from a shared password)
- Robust connection handling:
  - heartbeats detect a dead link within a few seconds
  - automatic reconnect with backoff
  - if the link drops while you're on the other screen, your pointer comes home immediately
  - keys/buttons held on the remote side are released, so nothing gets "stuck"
  - panic key: press **Esc twice** to bring the pointer back

## Install

Download the latest version from the
[Releases](https://github.com/jacksonkr/opensharemouse/releases/latest) page and
install it on each computer. You don't need Python.

- **Windows**: download the `windows.zip` file, unzip it somewhere permanent and run
  `OpenShareMouse.exe`. It isn't code-signed yet, so if Windows says "Windows
  protected your PC", click **More info → Run anyway**. When Windows Firewall asks,
  allow it on **Private networks**.
- **macOS** (Apple silicon, macOS 14 or later): download the `macos.dmg` file, open it
  and drag OpenShareMouse to Applications. It's signed and notarized by Apple. Turn it
  on under **System Settings → Privacy & Security → Accessibility** and
  **Input Monitoring** when asked.

A setup page opens in your browser the first time. Name the computer and pick a
password, and use the **same password on every computer**.

On an Intel Mac or an older macOS, install from source instead.

## Install from source

Requires Python 3.9+ on each computer (the one built into macOS works).

### Windows

```powershell
git clone https://github.com/jacksonkr/opensharemouse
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
git clone https://github.com/jacksonkr/opensharemouse
cd opensharemouse
python3 -m venv .venv
.venv/bin/pip install -e .
```

macOS needs two permissions: **System Settings → Privacy & Security →
Accessibility** and **→ Input Monitoring**. Turn them on for **OpenShareMouse**
(after `--install`) or for the terminal you run it from. OpenShareMouse asks
for them and continues by itself once they're on. Also allow incoming
connections if the macOS firewall asks.

## Run from source

Pick a password and use the **same one on every computer**:

```bash
opensharemouse --password "pick-something" --install
```

This saves the password, adds OpenShareMouse to the Start Menu (Windows) or
`~/Applications` (macOS), starts it at login, and launches it without a
console window. `opensharemouse --uninstall` removes the shortcuts again.
(To run it in a terminal instead: `opensharemouse --password ... --save --ui`.)

Started without a password and without a terminal (e.g. the packaged app opened from
Finder or the Start Menu), it opens a short setup page in your browser instead: this
computer's name and the shared password.

The computers find each other on the local network; the tray / menu bar icon turns
green when they connect. Clicking the icon opens the **Display Manager** in
your browser (also at `http://127.0.0.1:24852/` while OpenShareMouse runs). Drag a
computer's group of displays to where it sits on your desk; it's saved the moment you let go.
Edges snap together; the pointer only crosses where displays touch. The layout
is shared with all connected computers.

**Settings** (bottom left of the Display Manager) has the preferences:
switching (corners, require a key to switch), clipboard, keyboard shortcut style,
password and ports, fixed IP addresses, panic key, scroll/pointer speed.
Settings that need a restart offer a **Restart now** button; OpenShareMouse
also restarts by itself when its program files are updated (e.g. `git pull`).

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
- Copied files are *offered* to the other computers, which pull them over a
  separate encrypted connection (so a big copy never makes the mouse lag) into a
  temporary folder and put them on their own clipboard. Copies up to 100 MB are
  fetched at once; bigger ones when the pointer arrives, where you'd paste them.
  Copied images take the same route, as PNG.
- Dragging: at the edge, a file drag is recognised (macOS: the system drag
  pasteboard; Windows: a tiny OLE drop target under the pointer), cancelled
  there, and the files are fetched like a copy. The other computer then starts
  a real drag with them under your still-held button, so you drop them where
  you like. Let go too early and they land on the clipboard instead.
  After a move, the source computer bins the originals (only for files it
  dragged away); after a shortcut, the received copy is kept for it to point to.

## Development

```bash
pip install -e ".[dev]"
pytest
```

The tests run two complete nodes over real TCP on localhost with a fake input
backend, so they never touch your real mouse or keyboard.

## Roadmap

- [x] Mouse and keyboard sharing, Windows ⇄ macOS
- [x] Clipboard: text, formatting and images
- [x] Display Manager with shared layout and settings page
- [x] Copy/paste files between computers
- [x] Drag & drop files across screens
- [x] Tray / menu bar status icon, start at login
- [x] Standalone Windows and macOS apps (the macOS one is signed and notarized)
- [ ] Signed Windows app
- [ ] Linux

## Support

OpenShareMouse is free. If it's useful to you, you can
[buy me a coffee](https://buymeacoffee.com/bluernd).

## License

[MIT](LICENSE): free to use, modify and share.

## Privacy

OpenShareMouse collects nothing and never contacts the internet. See [PRIVACY.md](PRIVACY.md).
