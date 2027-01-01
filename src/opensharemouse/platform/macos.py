"""macOS backend: a CoreGraphics event tap for capture, CGEventPost for injection.

Needs pyobjc (Quartz, Cocoa, ApplicationServices) and two permissions for the
app that runs it (Terminal, iTerm, or the packaged app):
  System Settings > Privacy & Security > Accessibility
  System Settings > Privacy & Security > Input Monitoring
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
from typing import Optional

import objc
import Quartz
from AppKit import (NSURL, NSBitmapImageRep, NSEvent, NSNumber, NSPasteboard,
                    NSPasteboardTypeString, NSString)
from Foundation import NSData

from ..geometry import Rect
from ..keymap import MAC_TO_NAME, NAME_TO_MAC
from .base import INJECT_MAGIC, Backend, InputHandler

log = logging.getLogger("opensharemouse.macos")

# event types
EV_LDOWN, EV_LUP, EV_RDOWN, EV_RUP = 1, 2, 3, 4
EV_MOVED, EV_LDRAG, EV_RDRAG = 5, 6, 7
EV_KEYDOWN, EV_KEYUP, EV_FLAGS = 10, 11, 12
EV_SCROLL = 22
EV_ODOWN, EV_OUP, EV_ODRAG = 25, 26, 27
EV_TAP_DISABLED_TIMEOUT = 0xFFFFFFFE
EV_TAP_DISABLED_USER = 0xFFFFFFFF

_MASK = 0
for _t in (EV_LDOWN, EV_LUP, EV_RDOWN, EV_RUP, EV_MOVED, EV_LDRAG, EV_RDRAG, EV_KEYDOWN,
           EV_KEYUP, EV_FLAGS, EV_SCROLL, EV_ODOWN, EV_OUP, EV_ODRAG):
    _MASK |= 1 << _t

# event fields
F_CLICK_STATE = 1
F_BUTTON_NUMBER = 3
F_DELTA_X, F_DELTA_Y = 4, 5
F_KEYCODE = 9
F_SCROLL_AXIS1, F_SCROLL_AXIS2 = 11, 12
F_SOURCE_USER_DATA = 42
F_SCROLL_CONTINUOUS = 88
F_SCROLL_FIXED1, F_SCROLL_FIXED2 = 93, 94
F_SCROLL_POINT1, F_SCROLL_POINT2 = 96, 97

# flags
FLAG_CAPS = 0x10000
FLAG_NUMPAD = 0x200000
FLAG_FN = 0x800000
MOD_BITS = {  # name -> (generic mask, device-specific mask)
    "shift_l": (0x20000, 0x02), "shift_r": (0x20000, 0x04),
    "ctrl_l": (0x40000, 0x01), "ctrl_r": (0x40000, 0x2000),
    "alt_l": (0x80000, 0x20), "alt_r": (0x80000, 0x40),
    "meta_l": (0x100000, 0x08), "meta_r": (0x100000, 0x10),
}
_ARROWS = {"left", "right", "up", "down"}
_FN_KEYS = {"home", "end", "page_up", "page_down", "delete", "insert"} | \
    {f"f{i}" for i in range(1, 21)}

BUTTON_NUM = {"left": 0, "right": 1, "middle": 2, "x1": 3, "x2": 4}
NUM_BUTTON = {v: k for k, v in BUTTON_NUM.items()}

# scroll conversion (Windows wheel units: 120 per notch)
WIN_UNITS_PER_LINE = 120.0     # one mac wheel "line" ~ one PC wheel notch
PIXELS_PER_WIN_UNIT = 0.4      # injected: one PC notch = 48 px
WIN_UNITS_PER_PIXEL = 2.5      # trackpad pixels


def _check_accessibility(prompt: bool) -> bool:
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: prompt}))
    except Exception:  # older pyobjc
        return True


def _disable_app_nap():
    """Keep macOS from throttling us (App Nap / timer coalescing) while another
    app is in front: it delays network input and makes switching screens lag.
    Idle system sleep stays allowed. The returned token must be kept alive."""
    user_initiated = 0x00FFFFFF | (1 << 20)          # NSActivityUserInitiated
    idle_sleep_disabled = 1 << 20                     # NSActivityIdleSystemSleepDisabled
    latency_critical = 0xFF << 32                     # NSActivityLatencyCritical
    options = (user_initiated & ~idle_sleep_disabled) | latency_critical
    try:
        from Foundation import NSProcessInfo
        return NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            options, "Sharing mouse and keyboard")
    except Exception:
        log.debug("could not disable App Nap", exc_info=True)
        return None


def _permissions_ok(prompt: bool) -> bool:
    """Accessibility (to inject input) and Input Monitoring (to watch it)."""
    ax = _check_accessibility(prompt)
    try:
        listen = bool(Quartz.CGPreflightListenEventAccess())
        if prompt and not listen:
            Quartz.CGRequestListenEventAccess()
    except AttributeError:  # older macOS / pyobjc
        listen = True
    return ax and listen


def _listen_probe() -> bool:
    """CGPreflightListenEventAccess can keep answering no for the life of the
    process after Input Monitoring is switched on; making a listen-only event
    tap is the live check."""
    try:
        tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionListenOnly,
            Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown),
            lambda proxy, type_, event, refcon: event, None)
    except Exception:
        return False
    if tap is None:
        return False
    Quartz.CFMachPortInvalidate(tap)
    return True


def _permission_state() -> tuple:
    """(Accessibility, Input Monitoring preflight, event-tap probe)."""
    ax = _check_accessibility(False)
    try:
        listen = bool(Quartz.CGPreflightListenEventAccess())
    except AttributeError:  # older macOS / pyobjc
        listen = True
    return ax, listen, (_listen_probe() if ax and not listen else listen)


def _granted_now() -> bool:
    ax, _, probe = _permission_state()
    return ax and probe


def permissions_granted() -> bool:
    """Used by `--check-permissions` in a fresh process."""
    return _granted_now()


FRESH_CHECK_EVERY = 5.0   # seconds between checks in a new process while waiting
RESTARTED_FLAG = "--after-permission-restart"


def _child_env() -> dict:
    # a new, independent run of a PyInstaller build, not a child of this one
    return dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")


def _fresh_process_granted() -> bool:
    """Ask a new process of this same program. macOS can keep giving a running
    process its old answer after a permission is switched on, while a new
    process (same app, same signature, so the same permission entries) sees it."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--check-permissions"]
    else:
        cmd = [sys.executable, "-m", "opensharemouse", "--check-permissions"]
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env=_child_env(),
                              timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        log.debug("permission check in a new process failed", exc_info=True)
        return False


def _app_bundle() -> Optional[str]:
    """…/OpenShareMouse.app for the packaged app, else None."""
    if not getattr(sys, "frozen", False):
        return None
    exe = os.path.realpath(sys.executable)
    app = os.path.dirname(os.path.dirname(os.path.dirname(exe)))   # Contents/MacOS/x
    return app if app.endswith(".app") else None


def _restart_fresh() -> None:
    """Start this program again (after this process has let go of its ports)
    and leave: the new process gets the permissions this one can't see."""
    args = [a for a in sys.argv[1:] if a != RESTARTED_FLAG] + [RESTARTED_FLAG]
    app = _app_bundle()
    if app:
        # through LaunchServices, like opening it from Finder
        cmd = ["/bin/sh", "-c", 'sleep 1; exec /usr/bin/open -n "$0" --args "$@"', app] + args
    elif getattr(sys, "frozen", False):
        cmd = ["/bin/sh", "-c", 'sleep 1; exec "$@"', "sh", sys.executable] + args
    else:
        cmd = ["/bin/sh", "-c", 'sleep 1; exec "$@"', "sh",
               sys.executable, "-m", "opensharemouse"] + args
    log.warning("Permissions are on, but this process can't see them yet: restarting")
    logging.shutdown()
    subprocess.Popen(cmd, env=_child_env(), close_fds=True, start_new_session=True)
    os._exit(0)


def _wait_for_permissions(restarted: bool) -> None:
    # restart for this only once in a row, in case a new process is judged
    # differently from this one and would keep saying yes
    if restarted:
        log.warning("Still waiting after a restart: if it doesn't continue, remove "
                    "OpenShareMouse from both permission lists and add it again")
    last = None
    next_fresh = time.monotonic() + FRESH_CHECK_EVERY
    while True:
        state = _permission_state()
        if state != last:
            log.info("Permissions: Accessibility %s, Input Monitoring %s (event tap %s)",
                     *("on" if s else "off" for s in state))
            last = state
        if state[0] and state[2]:
            return
        if not restarted and time.monotonic() >= next_fresh:
            if _fresh_process_granted():
                _restart_fresh()
            next_fresh = time.monotonic() + FRESH_CHECK_EVERY
        time.sleep(1)


# NX_KEYTYPE_* codes for the media keys
_MEDIA_KEYS = {"volume_up": 0, "volume_down": 1, "volume_mute": 7, "media_play_pause": 16,
               "media_next": 17, "media_prev": 18}

_iokit: dict = {}


def _iokit_fn(name: str):
    """IOKit power-management functions, loaded through pyobjc."""
    if not _iokit:
        from Foundation import NSBundle
        bundle = NSBundle.bundleWithIdentifier_("com.apple.framework.IOKit")
        objc.loadBundleFunctions(bundle, _iokit, [
            ("IOPMAssertionCreateWithName", b"i@I@o^I"),
            ("IOPMAssertionRelease", b"iI"),
            ("IOPMAssertionDeclareUserActivity", b"i@io^I"),
        ])
    return _iokit[name]


class MacBackend(Backend):
    os_name = "macos"
    injects_when_locked = True   # posted events reach the lock screen's password field

    def __init__(self) -> None:
        self.handler: Optional[InputHandler] = None
        self._tap = None
        self._loop = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._error: Optional[str] = None
        self._capturing = False
        self._hidden = False
        self._src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateHIDSystemState)
        try:
            Quartz.CGEventSourceSetLocalEventsSuppressionInterval(self._src, 0.0)
        except Exception:
            pass
        self._mods: set[str] = set()
        self._buttons: set[str] = set()
        self._wheel_rem = [0.0, 0.0]
        self._click_count = 0
        self._last_click = (0.0, "", 0.0, 0.0)  # time, button, x, y
        self._pb = NSPasteboard.generalPasteboard()
        self._bg_cursor_enabled = False
        self._overlay = None

    # -- lifecycle ---------------------------------------------------------
    def start(self, handler: InputHandler) -> None:
        self.handler = handler
        self._activity = _disable_app_nap()
        restarted = RESTARTED_FLAG in sys.argv     # added by _restart_fresh
        if not _permissions_ok(prompt=True):
            from ..shell import notify_user
            notify_user(
                "OpenShareMouse needs permission",
                "In System Settings > Privacy & Security, turn on OpenShareMouse under both "
                "Accessibility and Input Monitoring. OpenShareMouse continues by itself once "
                "both are on. If it still isn't working, quit OpenShareMouse and open it again.")
            subprocess.Popen(["/usr/bin/open", "x-apple.systempreferences:"
                              "com.apple.preference.security?Privacy_Accessibility"])
            log.warning("Waiting for Accessibility and Input Monitoring permission…")
            # wait for as long as it takes: giving up looked like a crash to users
            # who turned the permissions on later
            _wait_for_permissions(restarted)
            log.info("Permissions granted")
        for attempt in range(6):
            self._error = None
            self._ready.clear()
            self._thread = threading.Thread(target=self._run, name="osm-tap", daemon=True)
            self._thread.start()
            self._ready.wait(5)
            if not self._error:
                return
            time.sleep(0.5)
        raise RuntimeError(self._error)

    def stop(self) -> None:
        if self._capturing:
            x, y = self.cursor_pos()
            self.end_capture(x, y)
        self.set_cursor_hidden(False)
        if self._loop is not None:
            Quartz.CFRunLoopStop(self._loop)

    def _run(self) -> None:
        tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                      Quartz.kCGEventTapOptionDefault, _MASK, self._tap_cb, None)
        if tap is None:
            self._error = (
                "Could not watch the keyboard and mouse. In System Settings > Privacy & "
                "Security, turn on OpenShareMouse (or the Terminal you started it from) under "
                "Input Monitoring and Accessibility, then start it again.")
            self._ready.set()
            return
        self._tap = tap
        source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(self._loop, source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        self._ready.set()
        Quartz.CFRunLoopRun()

    # -- drag & drop -------------------------------------------------------------
    def _drag_pb(self):
        if getattr(self, "_dragpb", None) is None:
            from .dnd_macos import DragPasteboard
            self._dragpb = DragPasteboard()
        return self._dragpb

    def drag_files(self, x, y):
        return self._drag_pb().files()

    def cancel_drag(self, origin) -> None:
        for down in (True, False):                      # Esc cancels a drag
            ev = Quartz.CGEventCreateKeyboardEvent(self._src, 53, down)
            self._post(ev, 0)
        time.sleep(0.06)
        if origin:
            self.inject_move(origin[0], origin[1], 0, 0)
            time.sleep(0.03)
        self.inject_button("left", False)

    def start_drag(self, paths, x, y, done=None, native=False) -> None:
        if getattr(self, "_dragger", None) is None:
            from .dnd_macos import DragStarter
            self._dragger = DragStarter()
        self._dragger.start(paths, x, y, lambda: self.inject_button("left", True), done, native)

    def trash(self, paths) -> bool:
        from AppKit import NSURL, NSFileManager
        ok = True
        with objc.autorelease_pool():
            fm = NSFileManager.defaultManager()
            for p in paths:
                res = fm.trashItemAtURL_resultingItemURL_error_(
                    NSURL.fileURLWithPath_(p), None, None)
                if not (res[0] if isinstance(res, tuple) else res):
                    ok = False
        return ok

    def user_active(self) -> None:
        # kIOPMUserActiveLocal: like touching the trackpad - wakes the display
        ret, _ = _iokit_fn("IOPMAssertionDeclareUserActivity")(
            "OpenShareMouse: shared keyboard and mouse in use", 0, None)
        if ret != 0:
            log.debug("IOPMAssertionDeclareUserActivity failed: %#x", ret)

    def keep_awake(self, on: bool) -> None:
        if on and not getattr(self, "_sleep_assertion", None):
            ret, aid = _iokit_fn("IOPMAssertionCreateWithName")(
                "PreventUserIdleSystemSleep", 255, "OpenShareMouse: connected to other computers",
                None)
            if ret == 0:
                self._sleep_assertion = aid
        elif not on and getattr(self, "_sleep_assertion", None):
            _iokit_fn("IOPMAssertionRelease")(self._sleep_assertion)
            self._sleep_assertion = None

    def screen_locked(self) -> bool:
        with objc.autorelease_pool():
            d = Quartz.CGSessionCopyCurrentDictionary()
            return bool(d and d.get("CGSSessionScreenIsLocked"))

    def health_check(self) -> None:
        if self._tap is not None and not Quartz.CGEventTapIsEnabled(self._tap):
            log.warning("Event tap was disabled by macOS; re-enabling")
            Quartz.CGEventTapEnable(self._tap, True)

    # -- tap -----------------------------------------------------------------
    def _tap_cb(self, proxy, etype, event, refcon):
        try:
            if etype in (EV_TAP_DISABLED_TIMEOUT, EV_TAP_DISABLED_USER):
                if self._tap is not None:
                    Quartz.CGEventTapEnable(self._tap, True)
                return event
            if Quartz.CGEventGetIntegerValueField(event, F_SOURCE_USER_DATA) == INJECT_MAGIC:
                return event
            if self.handler is not None and self._dispatch(etype, event):
                return None
        except Exception:
            log.exception("event tap")
        return event

    def _dispatch(self, etype: int, ev) -> bool:
        h = self.handler
        assert h is not None
        if etype in (EV_MOVED, EV_LDRAG, EV_RDRAG, EV_ODRAG):
            loc = Quartz.CGEventGetLocation(ev)
            if self._capturing:
                dx = Quartz.CGEventGetIntegerValueField(ev, F_DELTA_X)
                dy = Quartz.CGEventGetIntegerValueField(ev, F_DELTA_Y)
                return h.on_mouse_move(loc.x, loc.y, dx, dy)
            return h.on_mouse_move(loc.x, loc.y, 0, 0)
        if etype in (EV_LDOWN, EV_LUP):
            if etype == EV_LDOWN:
                self._drag_pb().button_down()
            return h.on_mouse_button("left", etype == EV_LDOWN)
        if etype in (EV_RDOWN, EV_RUP):
            return h.on_mouse_button("right", etype == EV_RDOWN)
        if etype in (EV_ODOWN, EV_OUP):
            num = Quartz.CGEventGetIntegerValueField(ev, F_BUTTON_NUMBER)
            btn = NUM_BUTTON.get(num)
            if btn is None:
                return self._capturing
            return h.on_mouse_button(btn, etype == EV_ODOWN)
        if etype == EV_SCROLL:
            if Quartz.CGEventGetIntegerValueField(ev, F_SCROLL_CONTINUOUS):
                dy = Quartz.CGEventGetIntegerValueField(ev, F_SCROLL_POINT1) * WIN_UNITS_PER_PIXEL
                dx = Quartz.CGEventGetIntegerValueField(ev, F_SCROLL_POINT2) * WIN_UNITS_PER_PIXEL
            else:
                dy = Quartz.CGEventGetDoubleValueField(ev, F_SCROLL_FIXED1) * WIN_UNITS_PER_LINE
                dx = Quartz.CGEventGetDoubleValueField(ev, F_SCROLL_FIXED2) * WIN_UNITS_PER_LINE
            # macOS horizontal axis is positive to the left; the wire format is positive right
            return h.on_wheel(-dx, dy)
        if etype in (EV_KEYDOWN, EV_KEYUP):
            code = Quartz.CGEventGetIntegerValueField(ev, F_KEYCODE)
            return h.on_key(MAC_TO_NAME.get(code), etype == EV_KEYDOWN)
        if etype == EV_FLAGS:
            code = Quartz.CGEventGetIntegerValueField(ev, F_KEYCODE)
            name = MAC_TO_NAME.get(code)
            flags = Quartz.CGEventGetFlags(ev)
            if name == "caps_lock":
                # macOS reports a toggle, not press/release: send a full press.
                a = h.on_key(name, True)
                b = h.on_key(name, False)
                return a or b
            bits = MOD_BITS.get(name or "")
            if not bits:
                return self._capturing
            generic_mask, device_mask = bits
            if (flags & 0x2000) or (flags & 0x7F):  # device-specific bits present
                down = bool(flags & device_mask)
            else:
                down = bool(flags & generic_mask)
            return h.on_key(name, down)
        return False

    # -- geometry ------------------------------------------------------------
    def screens(self):
        err, ids, count = Quartz.CGGetActiveDisplayList(32, None, None)
        main = Quartz.CGMainDisplayID()
        rects = []
        for did in sorted(ids[:count], key=lambda d: d != main):
            b = Quartz.CGDisplayBounds(did)
            rects.append(Rect(b.origin.x, b.origin.y, b.size.width, b.size.height))
        return rects or [Rect(0, 0, 1440, 900)]

    def cursor_pos(self):
        loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return float(loc.x), float(loc.y)

    # -- capture ----------------------------------------------------------------
    def begin_capture(self) -> None:
        b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        park = (b.origin.x + b.size.width / 2, b.origin.y + b.size.height / 2)
        self._capturing = True
        Quartz.CGWarpMouseCursorPosition(park)
        Quartz.CGAssociateMouseAndMouseCursorPosition(False)

    def end_capture(self, x: float, y: float) -> None:
        self._capturing = False
        Quartz.CGWarpMouseCursorPosition((x, y))
        Quartz.CGAssociateMouseAndMouseCursorPosition(True)

    def show_locator(self, spot, arrows, follow) -> None:
        if self._overlay is None:
            from .overlay_macos import Overlay
            self._overlay = Overlay()
        self._overlay.show(spot, arrows, follow, self.screens())

    def warp_cursor(self, x: float, y: float) -> None:
        Quartz.CGWarpMouseCursorPosition((x, y))
        Quartz.CGAssociateMouseAndMouseCursorPosition(True)

    def _enable_background_cursor_control(self) -> None:
        """Let a background process hide the cursor (same trick Synergy uses)."""
        if self._bg_cursor_enabled:
            return
        self._bg_cursor_enabled = True
        try:
            cg = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            conn_fn = cg._CGSDefaultConnection
            conn_fn.restype = ctypes.c_int
            setp = cg.CGSSetConnectionProperty
            setp.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
            cid = conn_fn()
            key = NSString.stringWithString_("SetsCursorInBackground")
            val = NSNumber.numberWithBool_(True)
            setp(cid, cid, objc.pyobjc_id(key), objc.pyobjc_id(val))
        except Exception as e:
            log.debug("background cursor control unavailable: %s", e)

    def set_cursor_hidden(self, hidden: bool) -> None:
        if hidden == self._hidden:
            return
        self._enable_background_cursor_control()
        if hidden:
            Quartz.CGDisplayHideCursor(Quartz.CGMainDisplayID())
        else:
            Quartz.CGDisplayShowCursor(Quartz.CGMainDisplayID())
        self._hidden = hidden

    # -- injection --------------------------------------------------------------
    def _flags(self) -> int:
        f = 0
        for m in self._mods:
            g, d = MOD_BITS[m]
            f |= g | d
        if Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState) & FLAG_CAPS:
            f |= FLAG_CAPS
        return f

    def _post(self, ev, flags: Optional[int] = None) -> None:
        Quartz.CGEventSetIntegerValueField(ev, F_SOURCE_USER_DATA, INJECT_MAGIC)
        Quartz.CGEventSetFlags(ev, self._flags() if flags is None else flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)

    def inject_move(self, x, y, dx, dy) -> None:
        if "left" in self._buttons:
            etype, btn = EV_LDRAG, 0
        elif "right" in self._buttons:
            etype, btn = EV_RDRAG, 1
        elif self._buttons:
            etype, btn = EV_ODRAG, BUTTON_NUM[next(iter(self._buttons))]
        else:
            etype, btn = EV_MOVED, 0
        ev = Quartz.CGEventCreateMouseEvent(self._src, etype, (x, y), btn)
        Quartz.CGEventSetIntegerValueField(ev, F_DELTA_X, int(dx))
        Quartz.CGEventSetIntegerValueField(ev, F_DELTA_Y, int(dy))
        self._post(ev)

    def inject_button(self, button, down) -> None:
        num = BUTTON_NUM.get(button)
        if num is None:
            return
        x, y = self.cursor_pos()
        if button == "left":
            etype = EV_LDOWN if down else EV_LUP
        elif button == "right":
            etype = EV_RDOWN if down else EV_RUP
        else:
            etype = EV_ODOWN if down else EV_OUP
        if down:
            if button == "left":
                self._drag_pb().button_down()
            self._buttons.add(button)
            t, b, lx, ly = self._last_click
            now = time.monotonic()
            if (b == button and now - t <= NSEvent.doubleClickInterval()
                    and abs(x - lx) <= 4 and abs(y - ly) <= 4):
                self._click_count += 1
            else:
                self._click_count = 1
            self._last_click = (now, button, x, y)
        else:
            self._buttons.discard(button)
        ev = Quartz.CGEventCreateMouseEvent(self._src, etype, (x, y), num)
        Quartz.CGEventSetIntegerValueField(ev, F_CLICK_STATE, max(self._click_count, 1))
        self._post(ev)

    def inject_wheel(self, dx, dy) -> None:
        # Sent in pixels, which apps scroll smoothly. (Whole lines, like a
        # Mac's own notched wheel, made every PC notch a visible jump.)
        now = time.monotonic()
        rem = self._wheel_rem
        if now - getattr(self, "_wheel_t", 0.0) > 0.5:
            rem[0] = rem[1] = 0.0               # a new scroll: no stale leftovers
        self._wheel_t = now
        px, py = -dx * PIXELS_PER_WIN_UNIT, dy * PIXELS_PER_WIN_UNIT   # mac: positive = left
        if px and (px > 0) != (rem[0] > 0):
            rem[0] = 0.0                        # direction changed
        if py and (py > 0) != (rem[1] > 0):
            rem[1] = 0.0
        rem[0] += px
        rem[1] += py
        wx, wy = int(rem[0]), int(rem[1])
        if not wx and not wy:
            return
        rem[0] -= wx
        rem[1] -= wy
        ev = Quartz.CGEventCreateScrollWheelEvent(self._src, Quartz.kCGScrollEventUnitPixel, 2, wy, wx)
        self._post(ev)

    def _post_media(self, key: int, down: bool) -> None:
        """Volume and media keys are "system defined" events on macOS, not key
        presses (this is what the keys on a Mac keyboard send)."""
        flags = 0xA00 if down else 0xB00
        with objc.autorelease_pool():
            ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(  # noqa: E501
                14, (0, 0), flags, 0, 0, None, 8, (key << 16) | flags, -1)
            cg = ev.CGEvent()
            Quartz.CGEventSetIntegerValueField(cg, F_SOURCE_USER_DATA, INJECT_MAGIC)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, cg)

    def inject_key(self, name, down) -> None:
        if name in _MEDIA_KEYS:
            self._post_media(_MEDIA_KEYS[name], down)
            return
        code = NAME_TO_MAC.get(name)
        if code is None:
            return
        if name in MOD_BITS:
            if down:
                self._mods.add(name)
            else:
                self._mods.discard(name)
            ev = Quartz.CGEventCreateKeyboardEvent(self._src, code, down)
            Quartz.CGEventSetType(ev, EV_FLAGS)
            self._post(ev)
            return
        ev = Quartz.CGEventCreateKeyboardEvent(self._src, code, down)
        flags = self._flags()
        if name in _ARROWS:
            flags |= FLAG_NUMPAD | FLAG_FN
        elif name in _FN_KEYS:
            flags |= FLAG_FN
        elif name.startswith("kp_"):
            flags |= FLAG_NUMPAD
        self._post(ev, flags)

    # -- clipboard --------------------------------------------------------------
    def clipboard_seq(self) -> int:
        with objc.autorelease_pool():
            return int(self._pb.changeCount())

    def get_clipboard_text(self) -> Optional[str]:
        with objc.autorelease_pool():
            s = self._pb.stringForType_(NSPasteboardTypeString)
            return str(s) if s is not None else None

    def set_clipboard_text(self, text: str) -> None:
        with objc.autorelease_pool():
            self._pb.clearContents()
            self._pb.setString_forType_(text, NSPasteboardTypeString)

    def get_clipboard_formats(self) -> dict:
        out: dict = {}
        with objc.autorelease_pool():
            pb = self._pb
            types = set(str(t) for t in (pb.types() or []))
            if "public.html" in types:
                html = pb.stringForType_("public.html")
                if html:
                    out["html"] = str(html)
            if "public.rtf" in types:
                rtf = pb.dataForType_("public.rtf")
                if rtf:
                    out["rtf"] = bytes(rtf).decode("latin-1")
            png = pb.dataForType_("public.png") if "public.png" in types else None
            if png:
                out["png"] = bytes(png)
            elif "public.tiff" in types and "public.utf8-plain-text" not in types:
                # only an image (screenshots, Preview): convert it to PNG
                rep = NSBitmapImageRep.imageRepWithData_(pb.dataForType_("public.tiff"))
                data = rep.representationUsingType_properties_(4, {}) if rep else None  # PNG
                if data:
                    out["png"] = bytes(data)
        return out

    def set_clipboard_formats(self, formats: dict) -> None:
        with objc.autorelease_pool():
            pb = self._pb
            pb.clearContents()
            if formats.get("text"):
                pb.setString_forType_(formats["text"], NSPasteboardTypeString)
            if formats.get("html"):
                pb.setString_forType_(formats["html"], "public.html")
            if formats.get("rtf"):
                data = formats["rtf"].encode("latin-1", "replace")
                pb.setData_forType_(NSData.dataWithBytes_length_(data, len(data)), "public.rtf")
            png = formats.get("png")
            if png:
                data = NSData.dataWithBytes_length_(png, len(png))
                pb.setData_forType_(data, "public.png")
                rep = NSBitmapImageRep.imageRepWithData_(data)
                if rep is not None:   # many Mac apps only paste TIFF
                    pb.setData_forType_(rep.TIFFRepresentation(), "public.tiff")

    def get_clipboard_files(self) -> Optional[list]:
        with objc.autorelease_pool():
            urls = self._pb.readObjectsForClasses_options_(
                [NSURL], {"NSPasteboardURLReadingFileURLsOnlyKey": True})
            paths = [str(u.path()) for u in (urls or []) if u.isFileURL()]
            return paths or None

    def set_clipboard_files(self, paths) -> None:
        with objc.autorelease_pool():
            self._pb.clearContents()
            self._pb.writeObjects_([NSURL.fileURLWithPath_(p) for p in paths])
