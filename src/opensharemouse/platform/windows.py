"""Windows backend: low-level hooks for capture, SendInput for injection.

Uses only ctypes, no extra packages.
"""

from __future__ import annotations

import ctypes
import logging
import re
import threading
import time
from ctypes import wintypes as wt
from typing import Optional

from .. import imaging
from ..geometry import Rect
from ..keymap import NAME_TO_WIN_SCAN, NAME_TO_WIN_VK, WIN_SCAN_TO_NAME, WIN_VK_TO_NAME
from .base import INJECT_MAGIC, Backend, InputHandler

log = logging.getLogger("opensharemouse.windows")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0
WM_QUIT = 0x0012
WM_APP = 0x8000
WM_REHOOK = WM_APP + 1

WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_MOUSEMOVE = 0x200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x201, 0x202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x204, 0x205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x207, 0x208
WM_MOUSEWHEEL = 0x20A
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x20B, 0x20C
WM_MOUSEHWHEEL = 0x20E

LLKHF_EXTENDED = 0x01

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP = 0x0080, 0x0100
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x1, 0x2, 0x8

SM_CXSCREEN, SM_CYSCREEN = 0, 1
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79

CF_UNICODETEXT = 13
CF_HDROP = 15
CF_BITMAP = 2
CF_DIB = 8
CF_DIBV5 = 17
DROPEFFECT_COPY = 1
GMEM_MOVEABLE = 0x0002
HWND_MESSAGE = wt.HWND(-3)
SPI_SETCURSORS = 0x0057
OCR_IDS = (32512, 32513, 32514, 32515, 32516, 32642, 32643, 32644, 32645, 32646,
           32648, 32649, 32650, 32651)

# Modifier keys are identified by virtual key - more reliable than scan codes
# (e.g. right shift / AltGr quirks).
_VK_MODIFIERS = {
    0xA0: "shift_l", 0xA1: "shift_r", 0xA2: "ctrl_l", 0xA3: "ctrl_r",
    0xA4: "alt_l", 0xA5: "alt_r", 0x5B: "meta_l", 0x5C: "meta_r",
}
# Keys injected by virtual key rather than scan code.
_INJECT_VK = dict(NAME_TO_WIN_VK, pause=0x13, num_lock=0x90)


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD)]


def _sig(fn, argtypes, restype=wt.BOOL):
    fn.argtypes = argtypes
    fn.restype = restype


_sig(user32.SetWindowsHookExW, [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD], wt.HHOOK)
_sig(user32.CallNextHookEx, [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM], LRESULT)
_sig(user32.UnhookWindowsHookEx, [wt.HHOOK])
_sig(user32.GetMessageW, [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT], ctypes.c_int)
_sig(user32.TranslateMessage, [ctypes.POINTER(wt.MSG)])
_sig(user32.DispatchMessageW, [ctypes.POINTER(wt.MSG)], LRESULT)
_sig(user32.PostThreadMessageW, [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM])
_sig(user32.SendInput, [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int], wt.UINT)
_sig(user32.SetCursorPos, [ctypes.c_int, ctypes.c_int])
_sig(user32.GetCursorPos, [ctypes.POINTER(wt.POINT)])
_sig(user32.GetSystemMetrics, [ctypes.c_int], ctypes.c_int)
_sig(user32.EnumDisplayMonitors, [wt.HDC, ctypes.POINTER(wt.RECT), MONITORENUMPROC, wt.LPARAM])
_sig(user32.GetMonitorInfoW, [wt.HMONITOR, ctypes.POINTER(MONITORINFO)])
_sig(user32.OpenClipboard, [wt.HWND])
_sig(user32.CloseClipboard, [])
_sig(user32.EmptyClipboard, [])
_sig(user32.GetClipboardData, [wt.UINT], wt.HANDLE)
_sig(user32.SetClipboardData, [wt.UINT, wt.HANDLE], wt.HANDLE)
_sig(user32.GetClipboardSequenceNumber, [], wt.DWORD)
_sig(user32.IsClipboardFormatAvailable, [wt.UINT])
_sig(user32.CreateWindowExW, [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU,
                              wt.HINSTANCE, wt.LPVOID], wt.HWND)
_sig(user32.CreateCursor, [wt.HINSTANCE, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p], wt.HANDLE)
_sig(user32.SetSystemCursor, [wt.HANDLE, wt.DWORD])
_sig(user32.SystemParametersInfoW, [wt.UINT, wt.UINT, wt.LPVOID, wt.UINT])
_sig(kernel32.GetModuleHandleW, [wt.LPCWSTR], wt.HMODULE)
_sig(kernel32.GetCurrentThreadId, [], wt.DWORD)
_sig(kernel32.GlobalAlloc, [wt.UINT, ctypes.c_size_t], wt.HGLOBAL)
_sig(kernel32.GlobalLock, [wt.HGLOBAL], ctypes.c_void_p)
_sig(kernel32.GlobalUnlock, [wt.HGLOBAL])
_sig(kernel32.GlobalFree, [wt.HGLOBAL], wt.HGLOBAL)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_sig(shell32.DragQueryFileW, [wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT], wt.UINT)
_sig(user32.RegisterClipboardFormatW, [wt.LPCWSTR], wt.UINT)
_sig(kernel32.GlobalSize, [wt.HGLOBAL], ctypes.c_size_t)
_sig(kernel32.SetThreadExecutionState, [wt.DWORD], wt.DWORD)
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
_sig(wtsapi32.WTSQuerySessionInformationW, [wt.HANDLE, wt.DWORD, ctypes.c_int,
                                            ctypes.POINTER(ctypes.c_void_p),
                                            ctypes.POINTER(wt.DWORD)])
_sig(wtsapi32.WTSFreeMemory, [ctypes.c_void_p], None)


def _make_dpi_aware() -> None:
    """Work in physical pixels so coordinates match across scaled monitors."""
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        user32.SetProcessDPIAware()


_make_dpi_aware()


class _PowerThrottling(ctypes.Structure):
    _fields_ = [("Version", wt.ULONG), ("ControlMask", wt.ULONG), ("StateMask", wt.ULONG)]


def _disable_power_throttling() -> None:
    """Opt out of Windows 11 'efficiency mode' (EcoQoS). Without a visible window
    Windows may run us on slow cores at low clock speed, which delays input."""
    try:
        kernel32.GetCurrentProcess.restype = wt.HANDLE
        kernel32.SetProcessInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
        kernel32.SetPriorityClass.argtypes = [wt.HANDLE, wt.DWORD]
        state = _PowerThrottling(1, 0x1 | 0x4, 0)  # EXECUTION_SPEED | IGNORE_TIMER_RESOLUTION: off
        kernel32.SetProcessInformation(kernel32.GetCurrentProcess(), 4,  # ProcessPowerThrottling
                                       ctypes.byref(state), ctypes.sizeof(state))
        kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x8000)  # ABOVE_NORMAL
    except (AttributeError, OSError):
        pass


class WindowsBackend(Backend):
    os_name = "windows"

    def __init__(self) -> None:
        self.handler: Optional[InputHandler] = None
        self._thread: Optional[threading.Thread] = None
        self._tid = 0
        self._ready = threading.Event()
        self._hook_error: Optional[str] = None
        self._mouse_hook = None
        self._kbd_hook = None
        # keep references so the callbacks are not garbage-collected
        self._mouse_proc = HOOKPROC(self._mouse_cb)
        self._kbd_proc = HOOKPROC(self._kbd_cb)
        self._capturing = False
        self._park = (0, 0)
        self._home = (0, 0)        # where capture parks the pointer
        self._warp_to = None       # a re-park we made: its move is not the user's
        self._last_slip_log = 0.0
        self._hidden = False
        self._wheel_rem = [0.0, 0.0]
        self._clip_hwnd = None
        self._overlay = None
        self._dnd = None
        self._last_hook_event = time.monotonic()

    # -- lifecycle ---------------------------------------------------------
    def start(self, handler: InputHandler) -> None:
        self.handler = handler
        _disable_power_throttling()
        self._restore_cursors()  # in case a previous run crashed while hidden
        self._thread = threading.Thread(target=self._hook_thread, name="osm-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        if self._hook_error:
            raise RuntimeError(self._hook_error)

    def stop(self) -> None:
        if self._capturing:
            x, y = self._park
            self.end_capture(x, y)
        self.set_cursor_hidden(False)
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(2)

    def _install_hooks(self) -> bool:
        hmod = kernel32.GetModuleHandleW(None)
        self._mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, hmod, 0)
        self._kbd_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kbd_proc, hmod, 0)
        return bool(self._mouse_hook and self._kbd_hook)

    def _remove_hooks(self) -> None:
        for h in (self._mouse_hook, self._kbd_hook):
            if h:
                user32.UnhookWindowsHookEx(h)
        self._mouse_hook = self._kbd_hook = None

    def _hook_thread(self) -> None:
        self._tid = kernel32.GetCurrentThreadId()
        if not self._install_hooks():
            self._hook_error = f"could not install input hooks (error {ctypes.get_last_error()})"
            self._ready.set()
            return
        self._ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_REHOOK and not msg.hWnd:
                self._remove_hooks()
                self._install_hooks()
                log.warning("Input hooks reinstalled")
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._remove_hooks()

    # -- drag & drop -------------------------------------------------------------
    def _dragdrop(self):
        if self._dnd is None:
            from .dnd_windows import DragDrop
            self._dnd = DragDrop(INJECT_MAGIC)
        return self._dnd

    def drag_files(self, x, y):
        return self._dragdrop().probe(x, y)

    def cancel_drag(self, origin) -> None:
        # Esc cancels the drag in whatever program started it; then let go
        # (over our probe window, or back at the origin, where nothing happens)
        self.inject_key("escape", True)
        self.inject_key("escape", False)
        time.sleep(0.06)
        if origin:
            self.inject_move(origin[0], origin[1], 0, 0)
            time.sleep(0.02)
        self._send(self._mouse_input(MOUSEEVENTF_LEFTUP))
        time.sleep(0.02)
        self._dragdrop().hide()

    def start_drag(self, paths, x, y, done=None, native=False) -> None:
        self._dragdrop().start(list(paths), x, y, done, native)

    def trash(self, paths) -> bool:
        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wt.HWND), ("wFunc", wt.UINT), ("pFrom", wt.LPCWSTR),
                        ("pTo", wt.LPCWSTR), ("fFlags", wt.WORD),
                        ("fAnyOperationsAborted", wt.BOOL), ("hNameMappings", wt.LPVOID),
                        ("lpszProgressTitle", wt.LPCWSTR)]
        FO_DELETE = 3
        flags = 0x4 | 0x10 | 0x40 | 0x400      # silent, no confirm, undoable, no error UI
        op = SHFILEOPSTRUCTW(None, FO_DELETE, "\0".join(paths) + "\0", None, flags)
        fn = ctypes.windll.shell32.SHFileOperationW
        fn.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
        return fn(ctypes.byref(op)) == 0 and not op.fAnyOperationsAborted

    def user_active(self) -> None:
        kernel32.SetThreadExecutionState(ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
        # A zero-distance mouse nudge resets the idle timer that the screen saver
        # and "lock after N minutes" use (SetThreadExecutionState doesn't).
        # Our own hook ignores it (INJECT_MAGIC), and the pointer doesn't move.
        self._send(self._mouse_input(MOUSEEVENTF_MOVE, 0, 0))

    def keep_awake(self, on: bool) -> None:
        kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))

    def screen_locked(self) -> bool:
        """The session is really locked (not just a screen saver, a UAC prompt
        or Ctrl+Alt+Del, which come and go)."""
        buf = ctypes.c_void_p()
        size = wt.DWORD()
        # WTSSessionInfoEx (25) for this session
        if not wtsapi32.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, ctypes.byref(buf),
                                                    ctypes.byref(size)):
            return False
        try:
            if size.value < 20:
                return False
            # WTSINFOEXW: Level, then (8-byte aligned) SessionId, SessionState, SessionFlags
            flags = ctypes.c_long.from_address(buf.value + 16).value
            return flags == 0          # WTS_SESSIONSTATE_LOCK
        finally:
            wtsapi32.WTSFreeMemory(buf)

    def _measure_from_cursor(self) -> None:
        """Movement is measured from the parked pointer. When this hook
        answers late (Python busy elsewhere), Windows lets that move through
        and the pointer slips off its spot; measured from the old spot, every
        later move would then carry the slip as a push in one direction.
        Measure from where the pointer really is."""
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        cur = (pt.x, pt.y)
        if cur == self._park:
            return
        now = time.monotonic()
        if now - self._last_slip_log > 10:
            self._last_slip_log = now
            log.info("Parked pointer slipped %d px (input hook answered late); compensating",
                     abs(cur[0] - self._park[0]) + abs(cur[1] - self._park[1]))
        self._park = cur

    def _repark(self, x: int, y: int) -> None:
        self._warp_to = (x, y)
        user32.SetCursorPos(x, y)

    def health_check(self) -> None:
        """Windows silently drops low-level hooks that respond too slowly.
        If we are capturing but the pointer escaped its parking spot, the
        hook is gone: put it back."""
        if not self._capturing or not self._tid:
            return
        x, y = self.cursor_pos()
        px, py = self._park
        idle = time.monotonic() - self._last_hook_event > 0.5
        if abs(x - px) + abs(y - py) > 40 and idle:
            log.warning("Input hook stopped responding; reinstalling")
            user32.PostThreadMessageW(self._tid, WM_REHOOK, 0, 0)
            self._park = self._home
            self._repark(*self._home)
        elif idle and (px, py) != self._home:
            # slipped earlier: back to the middle, away from the screen edges
            self._park = self._home
            self._repark(*self._home)

    # -- hooks -------------------------------------------------------------
    def _mouse_cb(self, n_code, w_param, l_param):
        if n_code == HC_ACTION and self.handler is not None:
            try:
                ms = MSLLHOOKSTRUCT.from_address(l_param)
                if ms.dwExtraInfo != INJECT_MAGIC:
                    self._last_hook_event = time.monotonic()
                    if self._on_mouse(w_param, ms):
                        return 1
            except Exception:
                log.exception("mouse hook")
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _on_mouse(self, msg: int, ms: MSLLHOOKSTRUCT) -> bool:
        h = self.handler
        assert h is not None
        if msg == WM_MOUSEMOVE:
            x, y = ms.pt.x, ms.pt.y
            if self._capturing:
                if self._warp_to == (x, y):          # our own re-park
                    self._warp_to = None
                    self._park = (x, y)
                    return True
                self._measure_from_cursor()
                return h.on_mouse_move(x, y, x - self._park[0], y - self._park[1])
            return h.on_mouse_move(x, y, 0, 0)
        if msg in (WM_LBUTTONDOWN, WM_LBUTTONUP):
            return h.on_mouse_button("left", msg == WM_LBUTTONDOWN)
        if msg in (WM_RBUTTONDOWN, WM_RBUTTONUP):
            return h.on_mouse_button("right", msg == WM_RBUTTONDOWN)
        if msg in (WM_MBUTTONDOWN, WM_MBUTTONUP):
            return h.on_mouse_button("middle", msg == WM_MBUTTONDOWN)
        if msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            which = "x1" if (ms.mouseData >> 16) == 1 else "x2"
            return h.on_mouse_button(which, msg == WM_XBUTTONDOWN)
        if msg == WM_MOUSEWHEEL:
            return h.on_wheel(0, ctypes.c_short(ms.mouseData >> 16).value)
        if msg == WM_MOUSEHWHEEL:
            return h.on_wheel(ctypes.c_short(ms.mouseData >> 16).value, 0)
        return False

    def _kbd_cb(self, n_code, w_param, l_param):
        if n_code == HC_ACTION and self.handler is not None:
            try:
                kb = KBDLLHOOKSTRUCT.from_address(l_param)
                if kb.dwExtraInfo != INJECT_MAGIC:
                    self._last_hook_event = time.monotonic()
                    down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    if self.handler.on_key(self._key_name(kb), down):
                        return 1
            except Exception:
                log.exception("keyboard hook")
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    @staticmethod
    def _key_name(kb: KBDLLHOOKSTRUCT) -> Optional[str]:
        name = _VK_MODIFIERS.get(kb.vkCode)
        if name:
            # AltGr sends a fake left-ctrl with scan code 0x21D; drop it.
            if name == "ctrl_l" and kb.scanCode & 0x200:
                return None
            return name
        scan = (kb.scanCode & 0xFF) | (0xE000 if kb.flags & LLKHF_EXTENDED else 0)
        if scan in (0xE02A, 0xE036):  # fake shifts generated around some keys
            return None
        return WIN_SCAN_TO_NAME.get(scan) or WIN_VK_TO_NAME.get(kb.vkCode)

    # -- geometry ------------------------------------------------------------
    def screens(self):
        found: list[tuple[bool, Rect]] = []

        def cb(hmon, _hdc, _rect, _data):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                found.append((bool(mi.dwFlags & 1),
                              Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)))
            return True

        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
        found.sort(key=lambda t: not t[0])  # primary first
        return [r for _, r in found] or [Rect(0, 0, user32.GetSystemMetrics(SM_CXSCREEN),
                                              user32.GetSystemMetrics(SM_CYSCREEN))]

    def cursor_pos(self):
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return float(pt.x), float(pt.y)

    # -- capture ----------------------------------------------------------------
    def begin_capture(self) -> None:
        cx = user32.GetSystemMetrics(SM_CXSCREEN) // 2
        cy = user32.GetSystemMetrics(SM_CYSCREEN) // 2
        self._park = self._home = (cx, cy)
        self._warp_to = None
        user32.SetCursorPos(cx, cy)
        self._capturing = True

    def end_capture(self, x: float, y: float) -> None:
        self._capturing = False
        user32.SetCursorPos(int(round(x)), int(round(y)))

    def show_locator(self, spot, arrows, follow) -> None:
        if self._overlay is None:
            from .overlay_windows import Overlay
            self._overlay = Overlay()
        self._overlay.show(spot, arrows, follow, self.screens())

    def warp_cursor(self, x: float, y: float) -> None:
        user32.SetCursorPos(int(round(x)), int(round(y)))

    def set_cursor_hidden(self, hidden: bool) -> None:
        if hidden == self._hidden:
            return
        if hidden:
            and_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128))
            xor_mask = (ctypes.c_ubyte * 128)()
            hinst = kernel32.GetModuleHandleW(None)
            for ocr in OCR_IDS:
                cur = user32.CreateCursor(hinst, 0, 0, 32, 32, and_mask, xor_mask)
                if cur:
                    user32.SetSystemCursor(cur, ocr)  # takes ownership of `cur`
        else:
            self._restore_cursors()
        self._hidden = hidden

    @staticmethod
    def _restore_cursors() -> None:
        user32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)

    # -- injection --------------------------------------------------------------
    @staticmethod
    def _send(*inputs: INPUT) -> None:
        arr = (INPUT * len(inputs))(*inputs)
        if user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)) != len(inputs):
            log.debug("SendInput blocked (error %d) - is an elevated window focused?",
                      ctypes.get_last_error())

    @staticmethod
    def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
        return INPUT(type=INPUT_MOUSE, u=_INPUTUNION(mi=MOUSEINPUT(
            dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0,
            dwExtraInfo=INJECT_MAGIC)))

    def inject_move(self, x, y, dx, dy) -> None:
        vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = max(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), 1)
        vh = max(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN), 1)
        nx = int((round(x) - vx + 0.5) * 65536 / vw)
        ny = int((round(y) - vy + 0.5) * 65536 / vh)
        self._send(self._mouse_input(
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny))

    _BUTTON_FLAGS = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
        "x1": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 1),
        "x2": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 2),
    }

    def inject_button(self, button, down) -> None:
        spec = self._BUTTON_FLAGS.get(button)
        if not spec:
            return
        self._send(self._mouse_input(spec[0] if down else spec[1], data=spec[2]))

    def inject_wheel(self, dx, dy) -> None:
        self._wheel_rem[0] += dx
        self._wheel_rem[1] += dy
        out = []
        for i, flag in ((1, MOUSEEVENTF_WHEEL), (0, MOUSEEVENTF_HWHEEL)):
            whole = int(self._wheel_rem[i])
            if whole:
                self._wheel_rem[i] -= whole
                out.append(self._mouse_input(flag, data=whole))
        if out:
            self._send(*out)

    def inject_key(self, name, down) -> None:
        flags = 0 if down else KEYEVENTF_KEYUP
        vk = _INJECT_VK.get(name)
        if vk is not None:
            ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=INJECT_MAGIC)
        else:
            scan = NAME_TO_WIN_SCAN.get(name)
            if scan is None:
                return
            flags |= KEYEVENTF_SCANCODE
            if scan & 0xE000:
                flags |= KEYEVENTF_EXTENDEDKEY
            ki = KEYBDINPUT(wVk=0, wScan=scan & 0xFF, dwFlags=flags, time=0,
                            dwExtraInfo=INJECT_MAGIC)
        self._send(INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(ki=ki)))

    # -- clipboard --------------------------------------------------------------
    def _open_clipboard(self) -> bool:
        if self._clip_hwnd is None:
            self._clip_hwnd = user32.CreateWindowExW(0, "STATIC", "OpenShareMouse clipboard", 0,
                                                     0, 0, 0, 0, HWND_MESSAGE, None, None, None)
        for _ in range(20):
            if user32.OpenClipboard(self._clip_hwnd):
                return True
            time.sleep(0.02)
        return False

    def clipboard_seq(self) -> int:
        return int(user32.GetClipboardSequenceNumber())

    def get_clipboard_text(self) -> Optional[str]:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        if not self._open_clipboard():
            return None
        try:
            h = user32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return None
            p = kernel32.GlobalLock(h)
            if not p:
                return None
            try:
                return ctypes.wstring_at(p)
            finally:
                kernel32.GlobalUnlock(h)
        finally:
            user32.CloseClipboard()

    def set_clipboard_text(self, text: str) -> None:
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        buf = ctypes.create_unicode_buffer(text)
        size = ctypes.sizeof(buf)
        if not self._open_clipboard():
            log.warning("Could not open the clipboard (another app is holding it)")
            return
        try:
            user32.EmptyClipboard()
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not h:
                return
            p = kernel32.GlobalLock(h)
            ctypes.memmove(p, buf, size)
            kernel32.GlobalUnlock(h)
            if not user32.SetClipboardData(CF_UNICODETEXT, h):
                kernel32.GlobalFree(h)
        finally:
            user32.CloseClipboard()

    # -- formatted text and images ------------------------------------------------
    def _fmt(self, name: str) -> int:
        return user32.RegisterClipboardFormatW(name)

    @staticmethod
    def _read(fmt: int) -> Optional[bytes]:
        """Bytes of a clipboard format (clipboard already open)."""
        if not user32.IsClipboardFormatAvailable(fmt):
            return None
        h = user32.GetClipboardData(fmt)
        if not h:
            return None
        size = kernel32.GlobalSize(h)
        p = kernel32.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.string_at(p, size)
        finally:
            kernel32.GlobalUnlock(h)

    def get_clipboard_formats(self) -> dict:
        out: dict = {}
        if not self._open_clipboard():
            return out
        try:
            html = self._read(self._fmt("HTML Format"))
            if html:
                out["html"] = _html_from_cf(html)
            rtf = self._read(self._fmt("Rich Text Format"))
            if rtf:
                out["rtf"] = rtf.split(b"\0", 1)[0].decode("latin-1")
            png = self._read(self._fmt("PNG"))
            if not png and not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                # only a bitmap (screenshots, "Copy image"): convert it
                dib = self._read(CF_DIBV5) or self._read(CF_DIB)
                png = imaging.dib_to_png(dib) if dib else None
            if png and imaging.png_size(png):
                out["png"] = png
        finally:
            user32.CloseClipboard()
        return {k: v for k, v in out.items() if v}

    def set_clipboard_formats(self, formats: dict) -> None:
        items = []
        text = formats.get("text")
        if text:
            t = text.replace("\r\n", "\n").replace("\n", "\r\n")
            items.append((CF_UNICODETEXT, (t + "\0").encode("utf-16-le")))
        if formats.get("html"):
            items.append((self._fmt("HTML Format"), _html_to_cf(formats["html"])))
        if formats.get("rtf"):
            items.append((self._fmt("Rich Text Format"),
                          formats["rtf"].encode("latin-1", "replace") + b"\0"))
        png = formats.get("png")
        hbm = _png_to_hbitmap(png) if png else None
        if png:
            items.append((self._fmt("PNG"), png))
        if not self._open_clipboard():
            log.warning("Could not open the clipboard (another app is holding it)")
            return
        try:
            user32.EmptyClipboard()
            for fmt, data in items:
                h = self._global(data)
                if h and not user32.SetClipboardData(fmt, h):
                    kernel32.GlobalFree(h)
            if hbm and not user32.SetClipboardData(CF_BITMAP, hbm):
                gdi32.DeleteObject(hbm)
        finally:
            user32.CloseClipboard()

    def get_clipboard_files(self) -> Optional[list]:
        if not user32.IsClipboardFormatAvailable(CF_HDROP):
            return None
        if not self._open_clipboard():
            return None
        try:
            h = user32.GetClipboardData(CF_HDROP)
            if not h:
                return None
            out = []
            for i in range(shell32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)):
                n = shell32.DragQueryFileW(h, i, None, 0)
                buf = ctypes.create_unicode_buffer(n + 1)
                shell32.DragQueryFileW(h, i, buf, n + 1)
                out.append(buf.value)
            return out or None
        finally:
            user32.CloseClipboard()

    @staticmethod
    def _global(data: bytes):
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        return h

    def set_clipboard_files(self, paths) -> None:
        # DROPFILES header (pFiles, pt.x, pt.y, fNC, fWide) + double-NUL-ended UTF-16 list
        names = "".join(p + "\0" for p in paths) + "\0"
        drop = ctypes.c_uint32(20).value.to_bytes(4, "little") + bytes(12) + \
            (1).to_bytes(4, "little") + names.encode("utf-16-le")
        effect = DROPEFFECT_COPY.to_bytes(4, "little")
        if not self._open_clipboard():
            log.warning("Could not open the clipboard (another app is holding it)")
            return
        try:
            user32.EmptyClipboard()
            for fmt, data in ((CF_HDROP, drop),
                              (user32.RegisterClipboardFormatW("Preferred DropEffect"), effect)):
                h = self._global(data)
                if h and not user32.SetClipboardData(fmt, h):
                    kernel32.GlobalFree(h)
        finally:
            user32.CloseClipboard()


# -- helpers: the Windows "HTML Format" and decoding PNG with GDI+ -------------------
def _html_from_cf(raw: bytes) -> str:
    """The HTML inside a CF_HTML block (a header with byte offsets, then HTML)."""
    raw = raw.split(b"\0", 1)[0]
    head = raw[:600].decode("ascii", "replace")
    offs = {}
    for key in ("StartHTML", "EndHTML", "StartFragment", "EndFragment"):
        m = re.search(key + r":(-?\d+)", head)
        if m:
            offs[key] = int(m.group(1))
    start, end = offs.get("StartHTML", -1), offs.get("EndHTML", -1)
    if start < 0 or end <= start:
        start, end = offs.get("StartFragment", 0), offs.get("EndFragment", len(raw))
    return raw[start:end].decode("utf-8", "replace")


def _html_to_cf(html: str) -> bytes:
    m = re.search(r"<body[^>]*>(.*)</body>", html, re.S | re.I)
    fragment = m.group(1) if m else html
    pre = "<html><body>\r\n<!--StartFragment-->"
    post = "<!--EndFragment-->\r\n</body></html>"
    header = ("Version:0.9\r\nStartHTML:{:010d}\r\nEndHTML:{:010d}\r\n"
              "StartFragment:{:010d}\r\nEndFragment:{:010d}\r\n")
    hlen = len(header.format(0, 0, 0, 0))
    body = (pre + fragment + post).encode("utf-8")
    sf = hlen + len(pre.encode())
    ef = sf + len(fragment.encode("utf-8"))
    return header.format(hlen, hlen + len(body), sf, ef).encode("ascii") + body + b"\0"


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", ctypes.c_uint32), ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", wt.BOOL), ("SuppressExternalCodecs", wt.BOOL)]


gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_sig(gdi32.DeleteObject, [wt.HANDLE])
_gdiplus = None


def _png_to_hbitmap(png: bytes):
    """Decode a PNG with GDI+ into a bitmap for apps that only paste bitmaps."""
    global _gdiplus
    try:
        if _gdiplus is None:
            g = ctypes.WinDLL("gdiplus")
            token = ctypes.c_size_t()
            inp = _GdiplusStartupInput(GdiplusVersion=1)
            if g.GdiplusStartup(ctypes.byref(token), ctypes.byref(inp), None) != 0:
                return None
            g.GdipCreateBitmapFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            g.GdipCreateHBITMAPFromBitmap.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.HBITMAP),
                                                      wt.DWORD]
            g.GdipDisposeImage.argtypes = [ctypes.c_void_p]
            _gdiplus = g
        shlwapi = ctypes.WinDLL("shlwapi")
        shlwapi.SHCreateMemStream.restype = ctypes.c_void_p
        shlwapi.SHCreateMemStream.argtypes = [ctypes.c_char_p, wt.UINT]
        stream = shlwapi.SHCreateMemStream(png, len(png))
        if not stream:
            return None
        bitmap = ctypes.c_void_p()
        hbm = wt.HBITMAP()
        try:
            if _gdiplus.GdipCreateBitmapFromStream(stream, ctypes.byref(bitmap)) != 0:
                return None
            if _gdiplus.GdipCreateHBITMAPFromBitmap(bitmap, ctypes.byref(hbm), 0xFFFFFFFF) != 0:
                hbm = wt.HBITMAP()
        finally:
            if bitmap:
                _gdiplus.GdipDisposeImage(bitmap)
            vtbl = ctypes.cast(stream, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])(stream)  # Release
        return hbm.value or None
    except (OSError, AttributeError):
        log.exception("decoding a clipboard image")
        return None
