import socket
import threading

import pytest

from opensharemouse import geometry, keymap
from opensharemouse.crypto import AuthError, derive_psk
from opensharemouse.geometry import Rect
from opensharemouse.node import Node
from opensharemouse.protocol import Connection

# --- geometry -----------------------------------------------------------------

ONE = [Rect(0, 0, 1920, 1080)]
# a 1920x1080 primary with a 1280x1024 monitor to its right, top-aligned
TWO = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1280, 1024)]


def test_edges_single_monitor():
    assert geometry.at_edge(ONE, 1919, 500, "right")
    assert not geometry.at_edge(ONE, 1918, 500, "right")
    assert geometry.at_edge(ONE, 0, 500, "left")
    assert geometry.at_edge(ONE, 10, 0, "top")
    assert geometry.at_edge(ONE, 10, 1079, "bottom")


def test_edges_two_monitors():
    # the seam between monitors is not an edge
    assert not geometry.at_edge(TWO, 1919, 500, "right")
    assert geometry.at_edge(TWO, 3199, 500, "right")
    # below the shorter right monitor, the primary's bottom is an edge
    assert geometry.at_edge(TWO, 2000, 1023, "bottom")
    assert geometry.at_edge(TWO, 100, 1079, "bottom")


def test_clamp_and_point_on_edge():
    assert geometry.clamp(TWO, 2500, 1050) == (2500, 1023)
    x, y = geometry.point_on_edge(ONE, "left", 0.5, inset=1)
    assert (x, y) == (1, pytest.approx(539.5))
    x, y = geometry.point_on_edge(TWO, "right", 0.0, inset=3)
    assert x == 3196 and y == 0
    # fraction maps onto the bounding box, then clamps onto a real monitor
    x, y = geometry.point_on_edge(TWO, "right", 1.0, inset=1)
    assert geometry.on_screen(TWO, x, y)


def test_edge_fraction():
    assert geometry.edge_fraction(ONE, 1919, 0, "right") == 0
    assert geometry.edge_fraction(ONE, 1919, 1079, "right") == 1


# --- keymap -------------------------------------------------------------------

def test_keymap_roundtrip():
    for name, scan in keymap.NAME_TO_WIN_SCAN.items():
        assert keymap.WIN_SCAN_TO_NAME[scan] == name
    for name, code in keymap.NAME_TO_MAC.items():
        assert keymap.MAC_TO_NAME[code] == name
    # every letter and digit exists on both systems
    for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
        assert ch in keymap.NAME_TO_WIN_SCAN and ch in keymap.NAME_TO_MAC


def test_swap_and_generic():
    assert keymap.swap_ctrl_meta("ctrl_l") == "meta_l"
    assert keymap.swap_ctrl_meta("meta_r") == "ctrl_r"
    assert keymap.swap_ctrl_meta("a") == "a"
    assert keymap.generic("alt_r") == "alt"


# --- protocol / crypto ---------------------------------------------------------

def _pair(pw_a, pw_b):
    a, b = socket.socketpair()
    out = {}

    def side(name, sock, initiator, pw, my_id):
        try:
            out[name] = Connection.establish(sock, initiator=initiator, my_id=my_id,
                                             my_name=name, my_os="test",
                                             psk=derive_psk(pw), address="local")
        except Exception as e:  # noqa: BLE001
            out[name] = e
            sock.close()

    ta = threading.Thread(target=side, args=("A", a, True, pw_a, "aaa"))
    tb = threading.Thread(target=side, args=("B", b, False, pw_b, "bbb"))
    ta.start(); tb.start(); ta.join(10); tb.join(10)
    return out


def test_handshake_and_messages():
    out = _pair("secret", "secret")
    a, b = out["A"], out["B"]
    assert isinstance(a, Connection) and isinstance(b, Connection)
    assert a.peer.name == "B" and b.peer.name == "A"
    assert a.initiator_id == b.initiator_id == "aaa"
    a.send({"t": "m", "x": 5, "y": -3})
    b.send({"t": "clip", "text": "héllo ✓"})
    assert b.recv() == {"t": "m", "x": 5, "y": -3}
    assert a.recv() == {"t": "clip", "text": "héllo ✓"}
    a.close(); b.close()


def test_wrong_password_rejected():
    out = _pair("secret", "different")
    assert isinstance(out["A"], (AuthError, ConnectionError, OSError))
    assert isinstance(out["B"], (AuthError, ConnectionError, OSError))
    assert any(isinstance(v, AuthError) for v in out.values())


def test_move_coalescing():
    batch = [("send", "p", {"t": "m", "x": 1, "y": 2}),
             ("send", "p", {"t": "m", "x": 3, "y": 4}),
             ("send", "p", {"t": "b", "b": "left", "d": True}),
             ("send", "p", {"t": "m", "x": 1, "y": 1})]
    out = Node._coalesce(batch)
    assert out[0][2] == {"t": "m", "x": 4, "y": 6}
    assert out[1][2]["t"] == "b"
    assert out[2][2] == {"t": "m", "x": 1, "y": 1}


# -- locate-pointer gestures --------------------------------------------------
class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _gestures(**off):
    from opensharemouse.locate import Gestures
    clock = _Clock()
    return Gestures(lambda kind: not off.get(kind), clock), clock


def test_double_ctrl_tap():
    g, c = _gestures()
    assert not g.key("ctrl_l", True)
    c.t += 0.1
    assert not g.key("ctrl_l", False)
    c.t += 0.2
    g.key("ctrl_r", True)
    c.t += 0.1
    assert g.key("ctrl_r", False)            # second tap fires


def test_ctrl_shortcut_is_not_a_tap():
    g, c = _gestures()
    for _ in range(2):                       # Ctrl+C twice
        g.key("ctrl_l", True)
        g.key("c", True)
        g.key("c", False)
        c.t += 0.1
        assert not g.key("ctrl_l", False)


def test_slow_or_held_ctrl_is_not_a_double_tap():
    g, c = _gestures()
    g.key("ctrl_l", True); c.t += 0.1; g.key("ctrl_l", False)
    c.t += 1.0                               # too slow
    g.key("ctrl_l", True); c.t += 0.1
    assert not g.key("ctrl_l", False)
    c.t += 0.1
    g.key("ctrl_l", True); c.t += 0.8        # held too long
    assert not g.key("ctrl_l", False)


def test_double_escape_and_switches():
    g, c = _gestures()
    assert not g.key("escape", True)
    c.t += 0.2
    assert g.key("escape", True)
    g2, c2 = _gestures(esc=True)             # switched off
    g2.key("escape", True); c2.t += 0.2
    assert not g2.key("escape", True)


def test_escape_autorepeat_is_ignored():
    g, c = _gestures()
    g.key("escape", True)
    c.t += 0.1
    assert not g.key("escape", True, repeat=True)


def test_shake():
    g, c = _gestures()
    fired = False
    for i in range(6):                       # quick left-right strokes of 80 px
        for _ in range(4):
            c.t += 0.02
            fired |= g.move(20 if i % 2 == 0 else -20, 0)
    assert fired


def test_jitter_and_slow_wiggle_are_not_a_shake():
    g, c = _gestures()
    for i in range(40):                      # tiny jitter
        c.t += 0.01
        assert not g.move(3 if i % 2 else -3, 1)
    for i in range(6):                       # big strokes, but slow
        c.t += 0.5
        assert not g.move(100 if i % 2 == 0 else -100, 0)
    g2, c2 = _gestures(shake=True)           # switched off
    for i in range(10):
        c2.t += 0.05
        assert not g2.move(100 if i % 2 == 0 else -100, 0)


# --- file copy helpers -----------------------------------------------------------
def test_safe_relpath_rejects_escapes():
    import pytest
    from opensharemouse.files import TransferError, safe_relpath
    assert safe_relpath("a/b.txt").parts == ("a", "b.txt")
    for bad in ("../x", "a/../../x", "/abs", "a//b", "a\\..\\b", "", "."):
        with pytest.raises(TransferError):
            safe_relpath(bad)


def test_manifest_limits_and_duplicates(tmp_path):
    import pytest
    from opensharemouse.files import TransferError, build_manifest
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    (tmp_path / "x" / "f.txt").write_bytes(b"12345")
    (tmp_path / "y" / "f.txt").write_bytes(b"6789")
    entries, total = build_manifest([str(tmp_path / "x" / "f.txt"),
                                     str(tmp_path / "y" / "f.txt")], 100)
    assert [e[0] for e in entries] == ["f.txt", "f (2).txt"] and total == 9
    with pytest.raises(TransferError):
        build_manifest([str(tmp_path / "x")], 3)


# --- clipboard images ------------------------------------------------------------
def _png_pixels(png):
    import struct
    import zlib
    w, h = struct.unpack(">II", png[16:24])
    ctype = png[25]
    idat, i = b"", 8
    while i < len(png):
        n = struct.unpack(">I", png[i:i + 4])[0]
        if png[i + 4:i + 8] == b"IDAT":
            idat += png[i + 8:i + 8 + n]
        i += 12 + n
    raw = zlib.decompress(idat)
    bpp = 4 if ctype == 6 else 3
    rows = [raw[y * (w * bpp + 1) + 1:(y + 1) * (w * bpp + 1)] for y in range(h)]
    return w, h, bpp, rows


def _dib(w, h, bpp, pixel_rows_bottom_up, comp=0):
    import struct
    stride = ((w * bpp + 31) // 32) * 4
    data = b"".join(r + bytes(stride - len(r)) for r in pixel_rows_bottom_up)
    hdr = struct.pack("<IiiHHIIiiII", 40, w, h, 1, bpp, comp, len(data), 0, 0, 0, 0)
    masks = struct.pack("<III", 0xFF0000, 0xFF00, 0xFF) if comp == 3 else b""
    return hdr + masks + data


def test_dib24_to_png_flips_and_swaps():
    from opensharemouse.imaging import dib_to_png
    # 3x2, bottom-up BGR: bottom row blue, top row red
    bottom = bytes([255, 0, 0]) * 3
    top = bytes([0, 0, 255]) * 3
    w, h, bpp, rows = _png_pixels(dib_to_png(_dib(3, 2, 24, [bottom, top])))
    assert (w, h, bpp) == (3, 2, 3)
    assert rows[0] == bytes([255, 0, 0]) * 3      # red on top
    assert rows[1] == bytes([0, 0, 255]) * 3


def test_dib32_zero_alpha_becomes_opaque():
    from opensharemouse.imaging import dib_to_png
    px = bytes([10, 20, 30, 0]) * 2
    _, _, bpp, rows = _png_pixels(dib_to_png(_dib(2, 1, 32, [px], comp=3)))
    assert bpp == 4 and rows[0] == bytes([30, 20, 10, 255]) * 2
    real = bytes([10, 20, 30, 128]) * 2
    _, _, _, rows = _png_pixels(dib_to_png(_dib(2, 1, 32, [real])))
    assert rows[0] == bytes([30, 20, 10, 128]) * 2


def test_dib_unsupported_is_none():
    from opensharemouse.imaging import dib_to_png
    assert dib_to_png(_dib(2, 1, 8, [bytes(2)])) is None
    assert dib_to_png(b"short") is None


def test_first_run_setup_page():
    import json as _json
    import urllib.error
    import urllib.request
    from opensharemouse.setup_page import SetupServer
    got = []
    s = SetupServer(0, 'My "PC"', False, lambda n, p: got.append((n, p)), "http://127.0.0.1:1/")
    assert s.start()
    port = s._httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    try:
        page = urllib.request.urlopen(base + "/").read().decode()
        assert s.token in page and "My &quot;PC&quot;" in page

        def post(body, token):
            req = urllib.request.Request(base + "/api/setup", data=_json.dumps(body).encode(),
                                         headers={"X-OSM-Token": token,
                                                  "Content-Type": "application/json"})
            try:
                return urllib.request.urlopen(req).status
            except urllib.error.HTTPError as e:
                return e.code

        assert post({"name": "x", "password": "longenough"}, "wrong") == 403
        assert post({"name": "x", "password": "short"}, s.token) == 400
        assert not got and not s.done.is_set()
        assert post({"name": "Desk PC", "password": "longenough"}, s.token) == 200
        assert got == [("Desk PC", "longenough")] and s.done.is_set()
        assert post({"name": "again", "password": "longenough"}, s.token) == 404   # once only
    finally:
        s.stop()
