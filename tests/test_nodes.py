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


def make_node(name, password="pw", screens=None, **kw):
    cfg = Config(id=kw.pop("id"), name=name, password=password, port=0, discovery=False, **kw)
    return Node(cfg, DummyBackend(screens))


def connect(a, b):
    assert wait_for(lambda: b.id in a.conns and a.id in b.conns)
    # both know each other's displays
    assert wait_for(lambda: len(a.world) == 2 and len(b.world) == 2)


def arrange(editor, others, pos):
    """Save a layout on `editor` and wait until every node has it."""
    lay = editor.set_layout("test", pos)
    for n in others:
        assert wait_for(lambda: n.cfg.layout["version"] >= lay["version"]
                        and n.cfg.layout["pos"] == lay["pos"])


@pytest.fixture
def pair():
    b = make_node("B", id="bbbb")
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}"])
    a.start()
    connect(a, b)
    arrange(a, [b], {"aaaa": [0, 0], "bbbb": [1920, 0]})  # B to the right of A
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
    assert a.backend.pos[0] == 1917  # just inside A's right edge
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


def test_panic_double_esc_returns_home_and_releases_remote_keys(pair):
    a, b = pair
    a.on_mouse_move(1919, 500, 0, 0)
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    a.on_key("ctrl_l", True)
    a.on_key("alt_l", True)
    assert wait_for(lambda: ("key", "alt_l", True) in b.backend.events)
    # first Esc is just a key press on the remote computer
    assert a.on_key("escape", True) is True
    assert a.on_key("escape", False) is True
    assert a.mode == Mode.CONTROLLING
    # a slow second press is also just a key press
    a._panic_last -= 1.0
    assert a.on_key("escape", True) is True
    # holding Esc (auto-repeat) must not count as a double press
    assert a.on_key("escape", True) is True
    assert a.on_key("escape", True) is True
    assert a.mode == Mode.CONTROLLING
    a.on_key("escape", False)
    # a quick second press brings the pointer home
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


def test_default_layouts_converge():
    b = make_node("B", id="bbbb")
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}"])
    a.start()
    try:
        connect(a, b)
        assert wait_for(lambda: a.cfg.layout == b.cfg.layout)
        pos = a.cfg.layout["pos"]
        # side by side, touching, so the pointer can cross
        assert abs(pos["aaaa"][0] - pos["bbbb"][0]) == 1920 and pos["aaaa"][1] == pos["bbbb"][1]
    finally:
        a.stop()
        b.stop()


def test_layout_edited_on_other_machine_partial_edge(pair):
    a, b = pair
    # B edits the layout: B's display now sits below A, shifted right by 500px
    arrange(b, [a], {"aaaa": [0, 0], "bbbb": [500, 1080]})
    # the old right edge no longer leads anywhere
    assert a.on_mouse_move(1919, 500, 0, 0) is False
    # bottom edge where nothing is below: no switch
    assert a.on_mouse_move(100, 1079, 0, 0) is False
    # bottom edge above B: switch, landing at the matching spot on B's top edge
    assert a.on_mouse_move(600, 1079, 0, 0) is True
    assert wait_for(lambda: events(b, "move"))
    assert events(b, "move")[0][1:] == (100, 1)
    # going back up returns to A at the same horizontal spot
    a.on_mouse_move(0, 0, 0, -50)
    assert wait_for(lambda: a.mode == Mode.LOCAL)
    assert a.backend.pos == (600, 1077)


def test_three_computers_walk_through():
    c = make_node("C", id="cccc")
    c.start()
    b = make_node("B", id="bbbb", peers=[f"127.0.0.1:{c.listen_port}"])
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}",
                                         f"127.0.0.1:{c.listen_port}"])
    a.start()
    try:
        assert wait_for(lambda: len(a.conns) == 2 and len(b.conns) == 2 and len(c.conns) == 2)
        assert wait_for(lambda: all(len(n.world) == 3 for n in (a, b, c)))
        arrange(a, [b, c], {"aaaa": [0, 0], "bbbb": [1920, 0], "cccc": [3840, 0]})
        a.on_mouse_move(1919, 300, 0, 0)
        assert wait_for(lambda: b.mode == Mode.CONTROLLED)
        a.on_mouse_move(0, 0, 3000, 0)  # straight across B into C
        assert wait_for(lambda: c.mode == Mode.CONTROLLED and c.controller == "aaaa")
        assert b.mode == Mode.LOCAL and a.target == "cccc"
        a.on_key("q", True)
        assert wait_for(lambda: ("key", "q", True) in c.backend.events)
        assert ("key", "q", True) not in b.backend.events
    finally:
        for n in (a, b, c):
            n.stop()


def test_switch_modifier_and_corners(pair):
    a, _ = pair
    a.cfg.switch_modifier = "ctrl"
    assert a.on_mouse_move(1919, 500, 0, 0) is False
    a.on_key("ctrl_r", True)
    a.cfg.switch_modifier = "ctrl"
    a.cfg.prevent_corners = True
    assert a.on_mouse_move(1919, 5, 0, 0) is False      # in the corner
    assert a.on_mouse_move(1919, 500, 0, 0) is True


@pytest.mark.parametrize("style, pc_to_mac, mac_to_pc", [
    ("system", "ctrl_l", "meta_l"),    # no translation: each OS keeps its own keys
    ("windows", "meta_l", "meta_l"),   # Ctrl+C copies on the Mac; PC untouched
    ("macos", "ctrl_l", "ctrl_l"),     # Cmd+C copies on the PC; Mac untouched
])
def test_shortcut_styles(style, pc_to_mac, mac_to_pc):
    mac = Node(Config(id="bbbb", name="Mac", password="pw", port=0, discovery=False),
               DummyBackend(os_name="macos"))
    mac.start()
    pc = Node(Config(id="aaaa", name="PC", password="pw", port=0, discovery=False,
                     peers=[f"127.0.0.1:{mac.listen_port}"]),
              DummyBackend(os_name="windows"))
    pc.start()
    try:
        connect(pc, mac)
        arrange(pc, [mac], {"aaaa": [0, 0], "bbbb": [1920, 0]})
        assert pc.shortcut_style == "system"          # the default
        # the setting is shared: changed on the Mac, it reaches the PC
        mac.ui_update_settings({"shortcuts": style})
        assert wait_for(lambda: pc.shortcut_style == style)

        # PC keyboard drives the Mac: press Ctrl
        pc.on_mouse_move(1919, 500, 0, 0)
        assert wait_for(lambda: mac.mode == Mode.CONTROLLED)
        pc.on_key("ctrl_l", True)
        assert wait_for(lambda: any(e[0] == "key" and e[2] for e in mac.backend.events))
        assert [e for e in mac.backend.events if e[0] == "key"][0] == ("key", pc_to_mac, True)
        pc.on_key("ctrl_l", False)
        pc.go_home()
        assert wait_for(lambda: mac.mode == Mode.LOCAL)

        # Mac keyboard drives the PC: press Cmd
        mac.on_mouse_move(0, 500, 0, 0)
        assert wait_for(lambda: pc.mode == Mode.CONTROLLED)
        mac.on_key("meta_l", True)
        assert wait_for(lambda: any(e[0] == "key" for e in pc.backend.events))
        assert [e for e in pc.backend.events if e[0] == "key"][0] == ("key", mac_to_pc, True)
    finally:
        pc.stop()
        mac.stop()
