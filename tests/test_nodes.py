"""End-to-end tests: two Nodes on localhost talking over real TCP, with fake
input backends so no real mouse or keyboard is touched."""

import time

import pytest

from opensharemouse.config import Config
from opensharemouse.node import Mode, Node
from opensharemouse.platform.dummy import DummyBackend


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def make_node(name, password="pw", **kw):
    cfg = Config(id=kw.pop("id"), name=name, password=password, port=0, discovery=False, **kw)
    return Node(cfg, DummyBackend())


@pytest.fixture
def pair():
    b = make_node("B", id="bbbb")
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}"], layout={"right": "B"})
    a.start()
    assert wait_for(lambda: "bbbb" in a.conns and "aaaa" in b.conns)
    assert wait_for(lambda: a._sides.get("right") == "bbbb" and b._sides.get("left") == "aaaa")
    yield a, b
    a.stop()
    b.stop()


def events(node, kind):
    return [e for e in node.backend.events if e[0] == kind]


def test_cross_move_type_and_return(pair):
    a, b = pair
    # not at the edge: nothing happens
    assert a.on_mouse_move(1000, 500, 0, 0) is False
    assert a.mode == Mode.LOCAL
    # hit the right edge -> pointer goes to B, entering on B's left edge
    assert a.on_mouse_move(1919, 540, 0, 0) is True
    assert a.mode == Mode.CONTROLLING and a.backend.captured
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    assert wait_for(lambda: events(b, "move"))
    assert events(b, "move")[0][1] == 1

    # movement is relative and owned by B
    assert a.on_mouse_move(0, 0, 100, 10) is True
    assert wait_for(lambda: any(e[1] == 101 for e in events(b, "move")))

    # keys and buttons are forwarded and swallowed locally
    assert a.on_key("c", True) is True
    assert a.on_key("c", False) is True
    assert a.on_mouse_button("left", True) is True
    assert a.on_mouse_button("left", False) is True
    assert a.on_wheel(0, 120) is True
    assert wait_for(lambda: ("key", "c", False) in b.backend.events)
    assert ("button", "left", True) in b.backend.events
    assert wait_for(lambda: events(b, "wheel"))

    # moving back past B's left edge returns the pointer to A
    assert a.on_mouse_move(0, 0, -500, 0) is True
    assert wait_for(lambda: a.mode == Mode.LOCAL)
    assert b.mode == Mode.LOCAL
    assert not a.backend.captured
    assert a.backend.pos[0] == 1916  # 3px inside A's right edge
    # local input flows normally again
    assert a.on_key("x", True) is False


def test_key_held_across_switch_is_released_locally(pair):
    a, b = pair
    assert a.on_key("shift_l", True) is False      # pressed while local
    a.on_mouse_move(1919, 500, 0, 0)               # cross while holding it
    assert a.mode == Mode.CONTROLLING
    # its release must reach the local OS, not the remote one
    assert a.on_key("shift_l", False) is False
    a.go_home()


def test_no_switch_while_button_held(pair):
    a, _ = pair
    a.on_mouse_button("left", True)
    assert a.on_mouse_move(1919, 500, 0, 0) is False
    assert a.mode == Mode.LOCAL
    a.on_mouse_button("left", False)
    assert a.on_mouse_move(1919, 500, 0, 0) is True


def test_hotkey_returns_home_and_releases_remote_keys(pair):
    a, b = pair
    a.on_mouse_move(1919, 500, 0, 0)
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    a.on_key("ctrl_l", True)
    a.on_key("alt_l", True)
    assert wait_for(lambda: ("key", "alt_l", True) in b.backend.events)
    assert a.on_key("escape", True) is True
    assert a.mode == Mode.LOCAL
    assert wait_for(lambda: b.mode == Mode.LOCAL)
    # B let go of the modifiers it was holding
    assert wait_for(lambda: ("key", "ctrl_l", False) in b.backend.events)
    assert ("key", "alt_l", False) in b.backend.events
    # the physical releases are swallowed instead of leaking anywhere
    assert a.on_key("ctrl_l", False) is True


def test_target_local_takeover(pair):
    a, b = pair
    a.on_mouse_move(1919, 500, 0, 0)
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    # someone moves B's own mouse
    b.on_mouse_move(900, 900, 0, 0)
    assert b.mode == Mode.LOCAL
    assert wait_for(lambda: a.mode == Mode.LOCAL)


def test_clipboard_both_ways(pair):
    a, b = pair
    a.backend.user_copies("hello from A")
    assert wait_for(lambda: b.backend.get_clipboard_text() == "hello from A")
    b.backend.user_copies("line1\nline2")
    assert wait_for(lambda: a.backend.get_clipboard_text() == "line1\nline2")
    # no echo back
    time.sleep(0.8)
    assert b.backend.get_clipboard_text() == "line1\nline2"


def test_disconnect_while_controlling_returns_pointer(pair):
    a, b = pair
    a.on_mouse_move(1919, 500, 0, 0)
    assert a.mode == Mode.CONTROLLING
    b.stop()
    assert wait_for(lambda: a.mode == Mode.LOCAL, timeout=8)
    assert not a.backend.captured


def test_reconnects_after_peer_restart():
    b = make_node("B", id="bbbb")
    b.start()
    port = b.listen_port
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{port}"])
    a.start()
    try:
        assert wait_for(lambda: "bbbb" in a.conns)
        b.stop()
        assert wait_for(lambda: "bbbb" not in a.conns, timeout=8)
        b2 = Node(Config(id="bbbb", name="B", password="pw", port=port, discovery=False),
                  DummyBackend())
        b2.start()
        try:
            assert wait_for(lambda: "bbbb" in a.conns, timeout=15)
        finally:
            b2.stop()
    finally:
        a.stop()


def test_wrong_password_does_not_connect():
    b = make_node("B", id="bbbb", password="one")
    b.start()
    a = make_node("A", id="aaaa", password="two", peers=[f"127.0.0.1:{b.listen_port}"])
    a.start()
    try:
        time.sleep(1.5)
        assert not a.conns and not b.conns
    finally:
        a.stop()
        b.stop()


def test_default_layout_is_consistent():
    b = make_node("B", id="bbbb")
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}"])
    a.start()
    try:
        assert wait_for(lambda: a._sides and b._sides)
        assert a._sides == {"right": "bbbb"}
        assert b._sides == {"left": "aaaa"}
    finally:
        a.stop()
        b.stop()
