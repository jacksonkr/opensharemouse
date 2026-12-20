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
    files_dir = kw.pop("files_dir", None)
    cfg = Config(id=kw.pop("id"), name=name, password=password, port=0, discovery=False, **kw)
    return Node(cfg, DummyBackend(screens), files_dir=files_dir)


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


def test_disconnect_while_controlling_returns_pointer(pair, monkeypatch):
    import opensharemouse.node as nodemod
    monkeypatch.setattr(nodemod, "RESUME_WAIT", 1.0)
    a, b = pair
    a.on_mouse_move(1919, 500, 0, 0)
    assert a.mode == Mode.CONTROLLING
    b.stop()
    assert wait_for(lambda: "bbbb" not in a.conns, timeout=8)
    assert a.mode == Mode.CONTROLLING                  # waits a moment for it...
    assert wait_for(lambda: a.mode == Mode.LOCAL, timeout=5)   # ...then gives up
    assert not a.backend.captured


def test_pointer_waits_for_a_restarting_computer():
    b = make_node("B", id="bbbb")
    b.start()
    port = b.listen_port
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{port}"])
    a.start()
    b2 = None
    try:
        connect(a, b)
        arrange(a, [b], {"aaaa": [0, 0], "bbbb": [1920, 0]})
        a.on_mouse_move(1919, 500, 0, 0)
        assert wait_for(lambda: b.mode == Mode.CONTROLLED)
        b.stop()                                       # B restarts (an update)
        assert wait_for(lambda: "bbbb" not in a.conns, timeout=8)
        b2 = Node(Config(id="bbbb", name="B", password="pw", port=port, discovery=False),
                  DummyBackend())
        b2.backend.pos = (700, 300)
        b2.start()
        assert wait_for(lambda: b2.mode == Mode.CONTROLLED, timeout=15)
        assert a.mode == Mode.CONTROLLING and a.target == "bbbb"
        assert b2._vpos == (700, 300)                  # the pointer stayed where it was
    finally:
        if b2:
            b2.stop()
        a.stop()


def test_restarted_controller_takes_the_pointer_back(tmp_path):
    b = make_node("B", id="bbbb")
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}"])
    a.start()
    a2 = None
    try:
        connect(a, b)
        arrange(a, [b], {"aaaa": [0, 0], "bbbb": [1920, 0]})
        a.on_mouse_move(1919, 500, 0, 0)
        assert wait_for(lambda: b.mode == Mode.CONTROLLED)
        resume = tmp_path / "resume.json"
        a.stop(resume_file=resume)                     # A restarts (an update)
        assert resume.exists()
        a2 = Node(Config(id="aaaa", name="A", password="pw", port=0, discovery=False,
                         peers=[f"127.0.0.1:{b.listen_port}"], layout=a.cfg.layout),
                  DummyBackend())
        a2.backend.pos = a.backend.pos
        a2.start()
        a2.resume_after_restart(resume)
        assert not resume.exists()
        assert wait_for(lambda: a2.mode == Mode.CONTROLLING and b.mode == Mode.CONTROLLED,
                        timeout=15)
    finally:
        if a2:
            a2.stop()
        b.stop()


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


def test_restarted_controller_leaves_it_if_its_mouse_was_used(tmp_path):
    b = make_node("B", id="bbbb")
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}"])
    a.start()
    a2 = None
    try:
        connect(a, b)
        arrange(a, [b], {"aaaa": [0, 0], "bbbb": [1920, 0]})
        a.on_mouse_move(1919, 500, 0, 0)
        assert wait_for(lambda: b.mode == Mode.CONTROLLED)
        resume = tmp_path / "resume.json"
        a.stop(resume_file=resume)
        a2 = Node(Config(id="aaaa", name="A", password="pw", port=0, discovery=False,
                         peers=[f"127.0.0.1:{b.listen_port}"], layout=a.cfg.layout),
                  DummyBackend())
        x, y = a.backend.pos
        a2.backend.pos = (x - 300, y + 200)            # someone moved this mouse meanwhile
        a2.start()
        a2.resume_after_restart(resume)
        assert wait_for(lambda: "bbbb" in a2.conns, timeout=15)
        time.sleep(0.5)
        assert a2.mode == Mode.LOCAL
    finally:
        if a2:
            a2.stop()
        b.stop()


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


def test_controlled_computer_keeps_its_own_switch_key(pair):
    """B wants Ctrl held to leave it, even when A's mouse moves the pointer."""
    a, b = pair
    b.cfg.switch_modifier = "ctrl"
    assert a.on_mouse_move(1919, 540, 0, 0) is True
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    assert a.on_mouse_move(0, 0, -500, 0) is True
    time.sleep(0.5)
    assert b.mode == Mode.CONTROLLED and a.mode == Mode.CONTROLLING
    assert a.on_key("ctrl_l", True) is True
    assert wait_for(lambda: "ctrl_l" in b._injected_raw)
    assert a.on_mouse_move(0, 0, -500, 0) is True
    assert wait_for(lambda: a.mode == Mode.LOCAL)


# what each key on one computer's keyboard becomes on the other computer
PC_KEYS = ("ctrl_l", "meta_l", "alt_l", "a")      # Ctrl, Win/Start, Alt, a letter
MAC_KEYS = ("ctrl_l", "alt_l", "meta_l", "a")     # Control, Option, Cmd, a letter


@pytest.mark.parametrize("style, pc_to_mac, mac_to_pc", [
    # keys keep their position: PC Alt = Mac Cmd, PC Win = Mac Option
    ("system", ("ctrl_l", "alt_l", "meta_l", "a"), ("ctrl_l", "meta_l", "alt_l", "a")),
    # Ctrl+C everywhere: on the Mac, Ctrl acts as Cmd
    ("windows", ("meta_l", "ctrl_l", "alt_l", "a"), ("ctrl_l", "alt_l", "meta_l", "a")),
    # Cmd+C everywhere: Mac Cmd acts as Ctrl on the PC; PC Alt is Cmd on the Mac
    ("macos", ("ctrl_l", "alt_l", "meta_l", "a"), ("meta_l", "alt_l", "ctrl_l", "a")),
])
def test_shortcut_styles(style, pc_to_mac, mac_to_pc):
    mac = Node(Config(id="bbbb", name="Mac", password="pw", port=0, discovery=False),
               DummyBackend(os_name="macos"))
    mac.start()
    pc = Node(Config(id="aaaa", name="PC", password="pw", port=0, discovery=False,
                     peers=[f"127.0.0.1:{mac.listen_port}"]),
              DummyBackend(os_name="windows"))
    pc.start()

    def pressed(node):
        return [e[1] for e in node.backend.events if e[0] == "key" and e[2]]

    try:
        connect(pc, mac)
        arrange(pc, [mac], {"aaaa": [0, 0], "bbbb": [1920, 0]})
        assert pc.shortcut_style == "system"          # the default
        # the setting is shared: changed on the Mac, it reaches the PC
        mac.ui_update_settings({"shortcuts": style})
        assert wait_for(lambda: pc.shortcut_style == style)

        # PC keyboard drives the Mac
        pc.on_mouse_move(1919, 500, 0, 0)
        assert wait_for(lambda: mac.mode == Mode.CONTROLLED)
        for k in PC_KEYS:
            pc.on_key(k, True)
        assert wait_for(lambda: len(pressed(mac)) == 4)
        assert tuple(pressed(mac)) == pc_to_mac
        for k in PC_KEYS:
            pc.on_key(k, False)
        pc.go_home()
        assert wait_for(lambda: mac.mode == Mode.LOCAL)

        # Mac keyboard drives the PC
        mac.on_mouse_move(0, 500, 0, 0)
        assert wait_for(lambda: pc.mode == Mode.CONTROLLED)
        for k in MAC_KEYS:
            mac.on_key(k, True)
        assert wait_for(lambda: len(pressed(pc)) == 4)
        assert tuple(pressed(pc)) == mac_to_pc
    finally:
        pc.stop()
        mac.stop()


def test_select_all_by_position():
    from opensharemouse.keymap import translate_modifier as t
    # default: PC keyboard on a Mac -> Alt+A is Cmd+A (select all), Start is Option
    assert t("alt_l", "system", "windows", "macos") == "meta_l"
    assert t("meta_l", "system", "windows", "macos") == "alt_l"
    assert t("ctrl_l", "system", "windows", "macos") == "ctrl_l"
    # same OS: never translated
    assert t("alt_l", "macos", "windows", "windows") == "alt_l"


def test_fast_move_past_edge_crosses(pair):
    """Windows reports a fast move's target position, already past the edge."""
    a, b = pair
    assert a.on_mouse_move(1960, 540, 0, 0) is True     # 40 px beyond the right edge
    assert a.mode == Mode.CONTROLLING
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    assert events(b, "move")[0][1] == 1                  # still enters at B's edge


def set_edges(a, b, **opts):
    """Change the shared edge options on `b`; wait until `a` has them too."""
    b.ui_update_settings(opts)
    assert wait_for(lambda: all(a.edge_options[k] == v for k, v in opts.items()))


def test_jump_gap_follows_direction(pair):
    a, b = pair
    # B sits 480 px right of A and 600 px lower: a gap, nothing touching
    arrange(a, [b], {"aaaa": [0, 0], "bbbb": [2400, 600]})
    assert a.edge_options == {"jump_gaps": False, "wrap_x": False, "wrap_y": False}
    a.on_mouse_move(1880, 688, 0, 0)
    assert a.on_mouse_move(1919, 700, 0, 0) is False      # off: stays at the edge
    assert a.mode == Mode.LOCAL

    set_edges(a, b, jump_gaps=True)
    a.on_mouse_move(1800, 664, 0, 0)                       # heading right and down
    assert a.on_mouse_move(1919, 700, 0, 0) is True
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    # the ray (119, 36) from (1919, 700) meets B's left edge at global y ~845
    x, y = events(b, "move")[0][1:]
    assert x == 1 and 230 <= y <= 260

    # heading level at a height where the ray misses B: stay put
    a.go_home()
    assert wait_for(lambda: b.mode == Mode.LOCAL)
    a.on_mouse_move(1800, 100, 0, 0)
    assert a.on_mouse_move(1919, 100, 0, 0) is False


def test_wrap_x_to_far_side(pair):
    a, b = pair                                    # B touches A's right edge
    assert a.on_mouse_move(0, 500, 0, 0) is False  # off: A's left edge leads nowhere
    set_edges(a, b, wrap_x=True)
    assert a.on_mouse_move(0, 500, 0, 0) is True   # wraps to B's right edge
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    assert events(b, "move")[0][1:] == (1919, 500)


def test_wrap_y_onto_own_displays(pair):
    a, b = pair
    set_edges(a, b, wrap_y=True)
    assert a.on_mouse_move(700, 0, 0, 0) is True   # top edge -> own bottom edge
    assert a.mode == Mode.LOCAL
    assert events(a, "warp")[-1][1:] == (700, 1079)
    # controlled side: B wraps on its own displays too
    a.on_mouse_move(1919, 300, 0, 0)
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    a.on_mouse_move(0, 0, 0, -400)                 # push past B's top edge
    assert wait_for(lambda: any(e[2] > 1000 for e in events(b, "move")))
    assert b.mode == Mode.CONTROLLED


def test_locate_pointer_on_other_computer(pair):
    a, b = pair
    a.on_mouse_move(1919, 400, 0, 0)                     # pointer goes to B
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    for _ in range(2):                                   # tap Ctrl twice on A
        a.on_key("ctrl_l", True)
        a.on_key("ctrl_l", False)
    # B owns the pointer: spotlight on B at (1, 400); A's display points at it
    assert wait_for(lambda: events(b, "locator") and events(a, "locator"))
    assert events(b, "locator")[0][1:] == ((1, 400), 0)
    assert events(a, "locator")[0][1:] == (None, 1)


def test_escape_twice_brings_pointer_home_and_highlights_it(pair):
    a, b = pair
    a.on_mouse_move(1919, 400, 0, 0)
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    a.on_key("escape", True); a.on_key("escape", False)
    a.on_key("escape", True); a.on_key("escape", False)
    assert wait_for(lambda: a.mode == Mode.LOCAL and events(a, "locator"))
    spot, arrows = events(a, "locator")[-1][1:]
    assert spot is not None and arrows == 0
    assert wait_for(lambda: events(b, "locator"))
    assert events(b, "locator")[-1][1:] == (None, 1)


def test_highlight_switched_off(pair):
    a, b = pair
    a.ui_update_settings({"highlight_pointer": False})
    for _ in range(2):
        a.on_key("ctrl_l", True)
        a.on_key("ctrl_l", False)
    time.sleep(0.3)
    assert not events(a, "locator") and not events(b, "locator")


# --- copying files ------------------------------------------------------------
@pytest.fixture
def file_pair(tmp_path):
    b = make_node("B", id="bbbb", files_dir=tmp_path / "recv_b")
    b.start()
    a = make_node("A", id="aaaa", peers=[f"127.0.0.1:{b.listen_port}"],
                  files_dir=tmp_path / "recv_a")
    a.start()
    connect(a, b)
    arrange(a, [b], {"aaaa": [0, 0], "bbbb": [1920, 0]})
    yield a, b, tmp_path
    a.stop()
    b.stop()


def _make_files(root):
    src = root / "src"
    (src / "Folder" / "sub").mkdir(parents=True)
    (src / "Folder" / "sub" / "deep.txt").write_bytes(b"deep")
    (src / "Folder" / "empty").mkdir()
    big = bytes(range(256)) * 5000     # bigger than one chunk
    (src / "photo.bin").write_bytes(big)
    return src, big


def test_copied_files_arrive_ready_to_paste(file_pair):
    a, b, tmp = file_pair
    src, big = _make_files(tmp)
    a.backend.user_copies_files([str(src / "photo.bin"), str(src / "Folder")])
    assert wait_for(lambda: events(b, "clipboard_files"))
    paths = events(b, "clipboard_files")[-1][1]
    from pathlib import Path
    names = sorted(Path(p).name for p in paths)
    assert names == ["Folder", "photo.bin"]
    got = {Path(p).name: Path(p) for p in paths}
    assert got["photo.bin"].read_bytes() == big
    assert (got["Folder"] / "sub" / "deep.txt").read_bytes() == b"deep"
    assert (got["Folder"] / "empty").is_dir()
    assert str(tmp / "recv_b") in paths[0]
    assert b.transfer["state"] == "done"
    # pasting them here must not bounce them back to A
    time.sleep(1)
    assert not events(a, "clipboard_files")


def test_big_files_wait_for_the_pointer(file_pair):
    a, b, tmp = file_pair
    b.cfg.files_prefetch_mb = 0
    src, _ = _make_files(tmp)
    a.backend.user_copies_files([str(src / "photo.bin")])
    assert wait_for(lambda: b._incoming is not None)
    time.sleep(0.5)
    assert not events(b, "clipboard_files")      # not fetched yet
    a.on_mouse_move(1919, 540, 0, 0)               # pointer goes to B
    assert wait_for(lambda: events(b, "clipboard_files"))


def test_copying_text_replaces_offered_files(file_pair):
    a, b, tmp = file_pair
    b.cfg.files_prefetch_mb = 0
    src, _ = _make_files(tmp)
    a.backend.user_copies_files([str(src / "photo.bin")])
    assert wait_for(lambda: b._incoming is not None)
    a.backend.user_copies("just text")
    assert wait_for(lambda: b.backend.get_clipboard_text() == "just text")
    assert b._incoming is None
    a.on_mouse_move(1919, 540, 0, 0)
    time.sleep(0.5)
    assert not events(b, "clipboard_files")


def test_file_sharing_off(file_pair):
    a, b, tmp = file_pair
    b.cfg.share_files = False
    src, _ = _make_files(tmp)
    a.backend.user_copies_files([str(src / "photo.bin")])
    time.sleep(1)
    assert b._incoming is None and not events(b, "clipboard_files")


# --- formatted text and images ------------------------------------------------------
def test_formatted_text_travels_with_the_text(pair):
    a, b = pair
    a.backend.user_copies("bold", html="<b>bold</b>", rtf="{\\rtf1 \\b bold}")
    assert wait_for(lambda: events(b, "clipboard_formats"))
    got = events(b, "clipboard_formats")[-1][1]
    assert got == {"text": "bold", "html": "<b>bold</b>", "rtf": "{\\rtf1 \\b bold}"}
    time.sleep(0.6)
    assert not events(a, "clipboard_formats") and not events(a, "clipboard")   # no echo


def test_copied_image_arrives(file_pair):
    a, b, _ = file_pair
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4000     # ~1 MB, several chunks
    a.backend.user_copies("", png=png)
    assert wait_for(lambda: events(b, "clipboard_formats"))
    got = events(b, "clipboard_formats")[-1][1]
    assert got == {"png": png}
    assert b.transfer is None


def test_plain_text_still_plain(pair):
    a, b = pair
    a.backend.user_copies("plain")
    assert wait_for(lambda: b.backend.get_clipboard_text() == "plain")
    assert events(b, "clipboard") and not events(b, "clipboard_formats")


# --- lock screen and sleep ------------------------------------------------------------
def test_locking_the_controlled_computer_returns_the_pointer(pair):
    a, b = pair
    a.on_mouse_move(1919, 540, 0, 0)
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    b.backend.locked = True
    assert wait_for(lambda: a.mode == Mode.LOCAL and not a.backend.captured, timeout=4)
    assert b.mode == Mode.LOCAL


def test_pointer_does_not_cross_onto_a_locked_screen(pair):
    a, b = pair
    b.backend.locked = True
    assert wait_for(lambda: b.id in a._peer_locked, timeout=4)
    a.on_mouse_move(1919, 540, 0, 0)
    assert a.mode == Mode.LOCAL
    b.backend.locked = False
    assert wait_for(lambda: b.id not in a._peer_locked, timeout=4)
    a.on_mouse_move(1919, 540, 0, 0)
    assert a.mode == Mode.CONTROLLING


def test_waking_from_sleep_reconnects(pair):
    a, b = pair
    old = a.conns[b.id]
    a._on_wake(120)
    assert old.closed
    assert wait_for(lambda: b.id in a.conns and a.conns[b.id] is not old
                    and a.id in b.conns, timeout=8)


def test_usable_lock_screen_keeps_the_pointer(pair):
    a, b = pair
    b.backend.injects_when_locked = True          # like a Mac: you can type the password
    b.backend.locked = True
    time.sleep(1.5)
    assert b.id not in a._peer_locked
    a.on_mouse_move(1919, 540, 0, 0)
    assert a.mode == Mode.CONTROLLING
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    a.on_key("a", True)
    assert wait_for(lambda: ("key", "a", True) in b.backend.events)
    time.sleep(1.2)
    assert b.mode == Mode.CONTROLLED              # not handed back


def test_sharing_counts_as_activity_and_keeps_awake(pair):
    a, b = pair
    assert wait_for(lambda: ("keep_awake", True) in a.backend.events, timeout=3)
    a.on_mouse_move(1919, 540, 0, 0)
    assert wait_for(lambda: ("active",) in b.backend.events)     # display woken on arrival
    a.on_mouse_move(0, 0, 5, 0)
    assert wait_for(lambda: ("active",) in a.backend.events)     # controller stays awake


def test_pushing_toward_a_sleeping_computer_wakes_it(pair, monkeypatch):
    a, b = pair
    sent = []
    monkeypatch.setattr("opensharemouse.wake.send_magic", lambda mac, ip=None: sent.append(mac))
    a.machine_meta[b.id]["mac"] = "aa:bb:cc:dd:ee:ff"
    b.stop()
    assert wait_for(lambda: b.id not in a.conns)
    a.on_mouse_move(1919, 540, 0, 0)
    assert a.mode == Mode.LOCAL
    assert wait_for(lambda: sent == ["aa:bb:cc:dd:ee:ff"])
    a.on_mouse_move(1919, 541, 0, 0)            # rate-limited: no second packet
    time.sleep(0.3)
    assert sent == ["aa:bb:cc:dd:ee:ff"]


# --- dragging files across the edge -----------------------------------------------------
def test_drag_files_onto_the_other_computer(file_pair):
    a, b, tmp = file_pair
    src, big = _make_files(tmp)
    a.on_mouse_button("left", True)
    a.backend.drag_paths = [str(src / "photo.bin")]
    assert a.on_mouse_move(1919, 540, 0, 0) is True
    assert wait_for(lambda: a.mode == Mode.CONTROLLING)
    assert ("cancel_drag", None) in a.backend.events          # cancelled at home
    assert wait_for(lambda: events(b, "start_drag"))           # carried on over there
    from pathlib import Path
    dragged = Path(events(b, "start_drag")[-1][1][0])
    assert dragged.name == "photo.bin" and dragged.read_bytes() == big
    assert "left" in b._injected_buttons
    a.on_mouse_button("left", False)                           # drop
    assert wait_for(lambda: ("button", "left", False) in b.backend.events)
    assert b._drag_in is None
    assert not events(b, "clipboard_files")                    # dropped, not pasted


def _drag_across(a, b, tmp):
    src, _ = _make_files(tmp)
    a.on_mouse_button("left", True)
    a.backend.drag_paths = [str(src / "photo.bin")]
    a.on_mouse_move(1919, 540, 0, 0)
    assert wait_for(lambda: events(b, "start_drag"))
    a.on_mouse_button("left", False)
    return src


@pytest.mark.parametrize("result", ["copy", None])
def test_copied_or_cancelled_drop_leaves_the_original(file_pair, result):
    a, b, tmp = file_pair
    src = _drag_across(a, b, tmp)
    b.backend.drag_done(result)
    time.sleep(0.3)
    assert not events(a, "trash")
    assert (src / "photo.bin").exists()


def test_moved_drop_bins_the_original(file_pair):
    a, b, tmp = file_pair
    src = _drag_across(a, b, tmp)
    b.backend.drag_done("move")
    assert wait_for(lambda: events(a, "trash"))
    assert events(a, "trash")[-1][1] == [str(src / "photo.bin")]


def test_move_only_for_files_that_were_dragged(file_pair):
    a, b, tmp = file_pair
    src, _ = _make_files(tmp)
    a.backend.user_copies_files([str(src / "photo.bin")])     # copied, not dragged
    assert wait_for(lambda: a._offers)
    oid = next(iter(a._offers))
    b._send(a.id, {"t": "moved", "id": oid})                   # a bogus "moved"
    time.sleep(0.3)
    assert not events(a, "trash")


def test_shortcut_drop_keeps_the_received_copy(file_pair):
    a, b, tmp = file_pair
    import opensharemouse.files as fxmod
    _drag_across(a, b, tmp)
    from pathlib import Path
    dragged = Path(events(b, "start_drag")[-1][1][0])
    b.backend.drag_done("link")
    assert (dragged.parent / fxmod.KEEP_MARK).exists()
    fxmod.cleanup(dragged.parent.parent, keep=0)
    assert dragged.exists()                                    # the shortcut still works


def test_drag_that_cannot_start_falls_back_to_paste(file_pair):
    a, b, tmp = file_pair
    src, _ = _make_files(tmp)
    a.on_mouse_button("left", True)
    a.backend.drag_paths = [str(src / "photo.bin")]
    a.on_mouse_move(1919, 540, 0, 0)
    assert wait_for(lambda: events(b, "start_drag"))
    b.backend.drag_done("failed")                              # the press missed the pad
    assert wait_for(lambda: events(b, "clipboard_files"))
    assert any(e[0] == "cancel_drag" for e in b.backend.events)   # stray press undone
    assert b._drag_in is None and "left" not in b._injected_buttons


def test_pointer_held_still_until_the_drag_starts(file_pair):
    a, b, tmp = file_pair
    src, _ = _make_files(tmp)
    a.on_mouse_button("left", True)
    a.backend.drag_paths = [str(src / "photo.bin")]
    a.on_mouse_move(1919, 540, 0, 0)
    assert wait_for(lambda: events(b, "start_drag"))
    before = b._vpos
    a.on_mouse_move(0, 0, 200, 0)                              # a fast move right then...
    time.sleep(0.2)
    assert b._vpos == before                                   # ...doesn't escape the pad
    b.backend.drag_done("started")                             # the press landed
    a.on_mouse_move(0, 0, 200, 0)
    assert wait_for(lambda: b._vpos != before)


def test_drag_carried_back_to_where_it_came_from(file_pair):
    a, b, tmp = file_pair
    src, _ = _make_files(tmp)
    a.on_mouse_button("left", True)
    a.backend.drag_paths = [str(src / "photo.bin")]
    a.on_mouse_move(1919, 540, 0, 0)                           # A -> B with the file
    assert wait_for(lambda: events(b, "start_drag"))
    b.backend.drag_done("started")
    a.on_mouse_move(0, 0, -5000, 0)                            # ...and back across B's left edge
    assert wait_for(lambda: a.mode == Mode.LOCAL)
    assert any(e[0] == "cancel_drag" for e in b.backend.events)   # B's drag ended
    assert wait_for(lambda: events(a, "start_drag"))           # A drags the original again
    assert events(a, "start_drag")[-1][1] == [str(src / "photo.bin")]
    assert a.backend.drag_native is True                       # the OS's own drag again
    assert b.backend.drag_native is False                      # (over there: copy by default)
    a.backend.drag_done("move")                                # moved within A by the OS
    time.sleep(0.2)
    assert not events(a, "trash") and not events(b, "trash")
    a.on_mouse_button("left", False)


def test_drag_from_b_carried_back_to_b(file_pair):
    a, b, tmp = file_pair
    src, _ = _make_files(tmp)
    a.on_mouse_move(1919, 540, 0, 0)                           # pointer on B
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    a.on_mouse_move(0, 0, 100, 0)
    a.on_mouse_button("left", True)
    assert wait_for(lambda: "left" in b._injected_buttons)
    b.backend.drag_paths = [str(src / "photo.bin")]
    a.on_mouse_move(0, 0, -5000, 0)                            # B -> A with the file
    assert wait_for(lambda: events(a, "start_drag"))
    a.backend.drag_done("started")
    assert a.on_mouse_move(1919, 540, 0, 0) is True            # back to B
    assert wait_for(lambda: a.mode == Mode.CONTROLLING)
    assert wait_for(lambda: events(b, "start_drag"))
    assert events(b, "start_drag")[-1][1] == [str(src / "photo.bin")]


def test_drag_back_from_the_other_computer(file_pair):
    a, b, tmp = file_pair
    src, _ = _make_files(tmp)
    a.on_mouse_move(1919, 540, 0, 0)                           # pointer on B
    assert wait_for(lambda: b.mode == Mode.CONTROLLED)
    a.on_mouse_move(0, 0, 100, 0)
    a.on_mouse_button("left", True)                            # press on B...
    assert wait_for(lambda: "left" in b._injected_buttons)
    b.backend.drag_paths = [str(src / "Folder")]               # ...and drag a folder
    a.on_mouse_move(0, 0, -500, 0)                             # back across B's left edge
    assert wait_for(lambda: a.mode == Mode.LOCAL)
    assert any(e[0] == "cancel_drag" and e[1] for e in b.backend.events)   # dropped at origin
    assert wait_for(lambda: events(a, "start_drag"))
    from pathlib import Path
    assert (Path(events(a, "start_drag")[-1][1][0]) / "sub" / "deep.txt").read_bytes() == b"deep"
    a.on_mouse_button("left", False)
    assert a._drag_in is None


def test_let_go_before_dragged_files_arrive(file_pair, monkeypatch):
    a, b, tmp = file_pair
    import opensharemouse.files as fxmod
    real = fxmod.receive

    def slow(*args, **kw):
        time.sleep(0.6)
        return real(*args, **kw)
    monkeypatch.setattr(fxmod, "receive", slow)
    src, _ = _make_files(tmp)
    a.on_mouse_button("left", True)
    a.backend.drag_paths = [str(src / "photo.bin")]
    a.on_mouse_move(1919, 540, 0, 0)
    assert wait_for(lambda: a.mode == Mode.CONTROLLING)
    a.on_mouse_button("left", False)                           # let go too early
    assert wait_for(lambda: events(b, "clipboard_files"))      # paste them instead
    assert not events(b, "start_drag")
    assert ("button", "left", True) not in b.backend.events    # no stray click


def test_button_held_without_files_does_not_cross(pair):
    a, b = pair
    a.on_mouse_button("left", True)                            # e.g. selecting text
    assert a.on_mouse_move(1919, 540, 0, 0) is False
    time.sleep(0.2)
    assert a.mode == Mode.LOCAL
