"""Platform-neutral key names.

Keys travel over the wire as names that describe a *physical* key position
(based on a US ANSI layout).  Each side translates the name to its own native
code, so the receiving machine's keyboard layout decides which character is
typed -- the same thing that happens with a real keyboard plugged into it.

Windows codes are set-1 scan codes; extended keys carry the 0xE000 prefix.
macOS codes are the kVK_* virtual key codes from HIToolbox/Events.h.
"""

from __future__ import annotations

# name, windows scan code, mac kVK code   (None = not available on that OS)
_TABLE: list[tuple[str, int | None, int | None]] = [
    # letters
    ("a", 0x1E, 0x00), ("b", 0x30, 0x0B), ("c", 0x2E, 0x08), ("d", 0x20, 0x02),
    ("e", 0x12, 0x0E), ("f", 0x21, 0x03), ("g", 0x22, 0x05), ("h", 0x23, 0x04),
    ("i", 0x17, 0x22), ("j", 0x24, 0x26), ("k", 0x25, 0x28), ("l", 0x26, 0x25),
    ("m", 0x32, 0x2E), ("n", 0x31, 0x2D), ("o", 0x18, 0x1F), ("p", 0x19, 0x23),
    ("q", 0x10, 0x0C), ("r", 0x13, 0x0F), ("s", 0x1F, 0x01), ("t", 0x14, 0x11),
    ("u", 0x16, 0x20), ("v", 0x2F, 0x09), ("w", 0x11, 0x0D), ("x", 0x2D, 0x07),
    ("y", 0x15, 0x10), ("z", 0x2C, 0x06),
    # number row
    ("1", 0x02, 0x12), ("2", 0x03, 0x13), ("3", 0x04, 0x14), ("4", 0x05, 0x15),
    ("5", 0x06, 0x17), ("6", 0x07, 0x16), ("7", 0x08, 0x1A), ("8", 0x09, 0x1C),
    ("9", 0x0A, 0x19), ("0", 0x0B, 0x1D),
    ("minus", 0x0C, 0x1B), ("equal", 0x0D, 0x18),
    # punctuation
    ("bracket_left", 0x1A, 0x21), ("bracket_right", 0x1B, 0x1E),
    ("backslash", 0x2B, 0x2A), ("semicolon", 0x27, 0x29), ("quote", 0x28, 0x27),
    ("grave", 0x29, 0x32), ("comma", 0x33, 0x2B), ("period", 0x34, 0x2F),
    ("slash", 0x35, 0x2C), ("intl_backslash", 0x56, 0x0A),
    # editing / whitespace
    ("escape", 0x01, 0x35), ("backspace", 0x0E, 0x33), ("tab", 0x0F, 0x30),
    ("enter", 0x1C, 0x24), ("space", 0x39, 0x31),
    ("insert", 0xE052, 0x72), ("delete", 0xE053, 0x75),
    ("home", 0xE047, 0x73), ("end", 0xE04F, 0x77),
    ("page_up", 0xE049, 0x74), ("page_down", 0xE051, 0x79),
    ("left", 0xE04B, 0x7B), ("right", 0xE04D, 0x7C),
    ("up", 0xE048, 0x7E), ("down", 0xE050, 0x7D),
    # modifiers
    ("shift_l", 0x2A, 0x38), ("shift_r", 0x36, 0x3C),
    ("ctrl_l", 0x1D, 0x3B), ("ctrl_r", 0xE01D, 0x3E),
    ("alt_l", 0x38, 0x3A), ("alt_r", 0xE038, 0x3D),
    ("meta_l", 0xE05B, 0x37), ("meta_r", 0xE05C, 0x36),  # Windows key / Command
    ("caps_lock", 0x3A, 0x39),
    ("menu", 0xE05D, 0x6E),
    # function keys
    ("f1", 0x3B, 0x7A), ("f2", 0x3C, 0x78), ("f3", 0x3D, 0x63), ("f4", 0x3E, 0x76),
    ("f5", 0x3F, 0x60), ("f6", 0x40, 0x61), ("f7", 0x41, 0x62), ("f8", 0x42, 0x64),
    ("f9", 0x43, 0x65), ("f10", 0x44, 0x6D), ("f11", 0x57, 0x67), ("f12", 0x58, 0x6F),
    ("f13", 0x64, 0x69), ("f14", 0x65, 0x6B), ("f15", 0x66, 0x71), ("f16", 0x67, 0x6A),
    ("f17", 0x68, 0x40), ("f18", 0x69, 0x4F), ("f19", 0x6A, 0x50), ("f20", 0x6B, 0x5A),
    # system
    ("print_screen", 0xE037, None), ("scroll_lock", 0x46, None),
    ("pause", 0x45, None), ("num_lock", 0xE045, 0x47),  # mac: keypad Clear
    # keypad
    ("kp_0", 0x52, 0x52), ("kp_1", 0x4F, 0x53), ("kp_2", 0x50, 0x54),
    ("kp_3", 0x51, 0x55), ("kp_4", 0x4B, 0x56), ("kp_5", 0x4C, 0x57),
    ("kp_6", 0x4D, 0x58), ("kp_7", 0x47, 0x59), ("kp_8", 0x48, 0x5B),
    ("kp_9", 0x49, 0x5C), ("kp_decimal", 0x53, 0x41), ("kp_enter", 0xE01C, 0x4C),
    ("kp_plus", 0x4E, 0x45), ("kp_minus", 0x4A, 0x4E),
    ("kp_multiply", 0x37, 0x43), ("kp_divide", 0xE035, 0x4B),
    ("kp_equal", 0x59, 0x51),
    # media
    ("volume_mute", 0xE020, 0x4A), ("volume_down", 0xE02E, 0x49),
    ("volume_up", 0xE030, 0x48),
    ("media_play_pause", 0xE022, None), ("media_next", 0xE019, None),
    ("media_prev", 0xE010, None), ("media_stop", 0xE024, None),
]

# Windows virtual-key fallbacks for keys whose scan code is unreliable
# (media keys are frequently reported with scan code 0).
WIN_VK_TO_NAME: dict[int, str] = {
    0xAD: "volume_mute", 0xAE: "volume_down", 0xAF: "volume_up",
    0xB0: "media_next", 0xB1: "media_prev", 0xB2: "media_stop",
    0xB3: "media_play_pause",
}
NAME_TO_WIN_VK: dict[str, int] = {v: k for k, v in WIN_VK_TO_NAME.items()}

WIN_SCAN_TO_NAME: dict[int, str] = {}
NAME_TO_WIN_SCAN: dict[str, int] = {}
MAC_TO_NAME: dict[int, str] = {}
NAME_TO_MAC: dict[str, int] = {}

for _name, _win, _mac in _TABLE:
    if _win is not None:
        WIN_SCAN_TO_NAME[_win] = _name
        NAME_TO_WIN_SCAN[_name] = _win
    if _mac is not None:
        MAC_TO_NAME[_mac] = _name
        NAME_TO_MAC[_name] = _mac

ALL_NAMES = frozenset(n for n, _, _ in _TABLE)

MODIFIERS = frozenset({
    "shift_l", "shift_r", "ctrl_l", "ctrl_r", "alt_l", "alt_r",
    "meta_l", "meta_r", "caps_lock",
})

_CTRL_META_SWAP = {
    "ctrl_l": "meta_l", "meta_l": "ctrl_l",
    "ctrl_r": "meta_r", "meta_r": "ctrl_r",
}


_ALT_META_SWAP = {
    "alt_l": "meta_l", "meta_l": "alt_l",
    "alt_r": "meta_r", "meta_r": "alt_r",
}


def swap_ctrl_meta(name: str) -> str:
    """Swap Ctrl <-> Windows/Command so Ctrl+C on a PC means Cmd+C on a Mac."""
    return _CTRL_META_SWAP.get(name, name)


def swap_alt_meta(name: str) -> str:
    """Swap Alt/Option <-> Windows/Command: maps keys by *position*.
    PC keyboards read Ctrl-Win-Alt-Space, Mac keyboards Control-Option-Command-Space,
    so a PC's Alt sits where a Mac's Command is, and its Win key where Option is."""
    return _ALT_META_SWAP.get(name, name)


def translate_modifier(name: str, style: str, src_os: str, dst_os: str) -> str:
    """Map a key typed on a `src_os` keyboard for a `dst_os` computer.

    style "system":  keys keep their position (PC Alt = Mac Cmd, PC Win = Mac Option),
                     so each computer uses its own shortcuts.
    style "windows": Ctrl+C etc. everywhere (on a Mac, Ctrl acts as Cmd).
    style "macos":   Cmd+C etc. everywhere (on a PC, Cmd acts as Ctrl; on a PC
                     keyboard Cmd is the Alt key).
    """
    if src_os == dst_os or {src_os, dst_os} != {"windows", "macos"}:
        return name
    if dst_os == "macos":            # PC keyboard driving a Mac
        if style == "windows":
            return swap_ctrl_meta(name)
        return swap_alt_meta(name)
    # Mac keyboard driving a PC
    if style == "macos":
        return swap_ctrl_meta(name)
    if style == "windows":
        return name
    return swap_alt_meta(name)


def generic(name: str) -> str:
    """'ctrl_l' -> 'ctrl' (used for hotkey matching)."""
    for prefix in ("shift", "ctrl", "alt", "meta"):
        if name.startswith(prefix + "_"):
            return prefix
    return name
