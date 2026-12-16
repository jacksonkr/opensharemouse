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
