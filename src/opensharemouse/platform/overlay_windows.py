"""Windows: "where is my pointer?" highlight.

Click-through, always-on-top layered windows, shaped with regions, so nothing
is drawn pixel by pixel:
  - the monitor with the pointer is dimmed, except for a circle around it,
    with a yellow ring that follows the pointer
  - every other monitor shows a big yellow arrow pointing toward the pointer
Everything fades out after about a second.
"""

from __future__ import annotations

import ctypes
import logging
import math
import queue
import threading
import time
from ctypes import wintypes as wt
from typing import Callable, List, Optional

log = logging.getLogger("opensharemouse.overlay")

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_TIMER, WM_APP = 0x0113, 0x8000
WS_POPUP = 0x80000000
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOPMOST = 0x80000, 0x20, 0x8
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
EX_STYLE = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
LWA_ALPHA = 0x2
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = wt.HWND(-1)
HWND_MESSAGE = wt.HWND(-3)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
RGN_DIFF = 4
WINDING = 2
BLACK_BRUSH = 4

DURATION = 1.0        # seconds on screen
FADE = 0.3            # the last part of it fades out
TICK_MS = 15
RADIUS = 110          # spotlight hole
RING = 9              # ring thickness
DIM_ALPHA = 120       # how dark the rest of the monitor gets (0-255)
SHAPE_ALPHA = 235
YELLOW = 0x0000CCFF   # COLORREF 0x00BBGGRR: RGB(255, 204, 0)
ARROW_BOX = 240


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


def _sig(fn, argtypes, restype=wt.BOOL):
    fn.argtypes = argtypes
    fn.restype = restype


_sig(user32.RegisterClassExW, [ctypes.POINTER(WNDCLASSEXW)], wt.ATOM)
_sig(user32.CreateWindowExW, [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU,
                              wt.HINSTANCE, wt.LPVOID], wt.HWND)
_sig(user32.DefWindowProcW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], LRESULT)
_sig(user32.DestroyWindow, [wt.HWND])
_sig(user32.PostMessageW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM])
_sig(user32.GetMessageW, [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT], ctypes.c_int)
_sig(user32.TranslateMessage, [ctypes.POINTER(wt.MSG)])
_sig(user32.DispatchMessageW, [ctypes.POINTER(wt.MSG)], LRESULT)
_sig(user32.SetTimer, [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID], ctypes.c_size_t)
_sig(user32.KillTimer, [wt.HWND, ctypes.c_size_t])
_sig(user32.SetLayeredWindowAttributes, [wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD])
_sig(user32.SetWindowRgn, [wt.HWND, wt.HRGN, wt.BOOL], ctypes.c_int)
_sig(user32.ShowWindow, [wt.HWND, ctypes.c_int])
_sig(user32.SetWindowPos, [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, wt.UINT])
_sig(gdi32.CreateRectRgn, [ctypes.c_int] * 4, wt.HRGN)
_sig(gdi32.CreateEllipticRgn, [ctypes.c_int] * 4, wt.HRGN)
_sig(gdi32.CreatePolygonRgn, [ctypes.POINTER(wt.POINT), ctypes.c_int, ctypes.c_int], wt.HRGN)
_sig(gdi32.CombineRgn, [wt.HRGN, wt.HRGN, wt.HRGN, ctypes.c_int], ctypes.c_int)
_sig(gdi32.DeleteObject, [wt.HANDLE])
_sig(gdi32.GetStockObject, [ctypes.c_int], wt.HANDLE)
_sig(gdi32.CreateSolidBrush, [wt.COLORREF], wt.HANDLE)
_sig(kernel32.GetModuleHandleW, [wt.LPCWSTR], wt.HMODULE)

# arrow pointing along +x, centred on (0, 0)
_ARROW = [(-90, -30), (15, -30), (15, -78), (100, 0), (15, 78), (15, 30), (-90, 30)]


class _Shape:
    def __init__(self, hwnd, alpha: int):
        self.hwnd = hwnd
        self.alpha = alpha


class Overlay:
    def __init__(self) -> None:
        self._requests: "queue.Queue" = queue.Queue()
        self._ready = threading.Event()
        self._ctl = None
        self._shapes: List[_Shape] = []
        self._start = 0.0
        self._follow: Optional[Callable[[], tuple]] = None
        self._spot_win = None        # (dim hwnd, monitor rect, ring hwnd)
        self._last_pos = None
        self._thread = threading.Thread(target=self._run, name="osm-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(3)

    # called from any thread
    def show(self, spot, arrows, follow, screens) -> None:
        if not self._ctl:
            return
        self._requests.put((spot, arrows, follow, list(screens)))
        user32.PostMessageW(self._ctl, WM_APP, 0, 0)

    # -- overlay thread ----------------------------------------------------------
    def _run(self) -> None:
        try:
            self._hinst = kernel32.GetModuleHandleW(None)
            self._proc = WNDPROC(self._wndproc)
            self._register("OSMOverlayCtl", None)
            self._register("OSMOverlayDim", gdi32.GetStockObject(BLACK_BRUSH))
            self._register("OSMOverlayShape", gdi32.CreateSolidBrush(YELLOW))
            self._ctl = user32.CreateWindowExW(0, "OSMOverlayCtl", None, 0, 0, 0, 0, 0,
                                               HWND_MESSAGE, None, self._hinst, None)
        except Exception:
            log.exception("overlay setup failed")
        finally:
            self._ready.set()
        if not self._ctl:
            return
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _register(self, name: str, brush) -> None:
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = self._hinst
        wc.hbrBackground = brush
        wc.lpszClassName = name
        user32.RegisterClassExW(ctypes.byref(wc))

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if hwnd == self._ctl:
                if msg == WM_APP:
                    req = None
                    while True:
                        try:
                            req = self._requests.get_nowait()
                        except queue.Empty:
                            break
                    if req:
                        self._begin(*req)
                    return 0
                if msg == WM_TIMER:
                    self._tick()
                    return 0
        except Exception:
            log.exception("overlay")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _window(self, cls: str, x: int, y: int, w: int, h: int, rgn, alpha: int):
        hwnd = user32.CreateWindowExW(EX_STYLE, cls, None, WS_POPUP, x, y, w, h,
                                      None, None, self._hinst, None)
        if not hwnd:
            gdi32.DeleteObject(rgn)
            return None
        user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA)
        user32.SetWindowRgn(hwnd, rgn, False)          # the window owns the region now
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        self._shapes.append(_Shape(hwnd, alpha))
        return hwnd

    @staticmethod
    def _hole_region(r, px: float, py: float):
        rgn = gdi32.CreateRectRgn(0, 0, r.w, r.h)
        cx, cy = int(px - r.x), int(py - r.y)
        hole = gdi32.CreateEllipticRgn(cx - RADIUS, cy - RADIUS, cx + RADIUS, cy + RADIUS)
        gdi32.CombineRgn(rgn, rgn, hole, RGN_DIFF)
        gdi32.DeleteObject(hole)
        return rgn

    @staticmethod
    def _ring_region():
        d = 2 * RADIUS
        outer = gdi32.CreateEllipticRgn(0, 0, d + 1, d + 1)
        inner = gdi32.CreateEllipticRgn(RING, RING, d + 1 - RING, d + 1 - RING)
        gdi32.CombineRgn(outer, outer, inner, RGN_DIFF)
        gdi32.DeleteObject(inner)
        return outer

    def _clear(self) -> None:
        user32.KillTimer(self._ctl, 1)
        for s in self._shapes:
            user32.DestroyWindow(s.hwnd)
        self._shapes = []
        self._spot_win = None
        self._follow = None

    def _begin(self, spot, arrows, follow, screens) -> None:
        self._clear()
        if spot:
            px, py = spot
            mon = next((r for r in screens if r.contains(px, py)), None)
            if mon is not None:
                dim = self._window("OSMOverlayDim", mon.x, mon.y, mon.w, mon.h,
                                   self._hole_region(mon, px, py), DIM_ALPHA)
                ring = self._window("OSMOverlayShape", int(px) - RADIUS, int(py) - RADIUS,
                                    2 * RADIUS + 1, 2 * RADIUS + 1, self._ring_region(),
                                    SHAPE_ALPHA)
                self._spot_win = (dim, mon, ring)
                self._last_pos = (int(px), int(py))
                self._follow = follow
        for r, (tx, ty) in arrows:
            cx, cy = r.x + r.w / 2, r.y + r.h / 2
            angle = math.atan2(ty - cy, tx - cx)
            ca, sa = math.cos(angle), math.sin(angle)
            pts = (wt.POINT * len(_ARROW))(*[
                wt.POINT(int(ARROW_BOX / 2 + x * ca - y * sa), int(ARROW_BOX / 2 + x * sa + y * ca))
                for x, y in _ARROW])
            rgn = gdi32.CreatePolygonRgn(pts, len(_ARROW), WINDING)
            self._window("OSMOverlayShape", int(cx - ARROW_BOX / 2), int(cy - ARROW_BOX / 2),
                         ARROW_BOX, ARROW_BOX, rgn, SHAPE_ALPHA)
        self._start = time.monotonic()
        if self._shapes:
            user32.SetTimer(self._ctl, 1, TICK_MS, None)

    def _tick(self) -> None:
        t = time.monotonic() - self._start
        if t >= DURATION:
            self._clear()
            return
        fade = min(1.0, (DURATION - t) / FADE)
        if self._follow and self._spot_win:
            try:
                px, py = self._follow()
                pos = (int(px), int(py))
                dim, mon, ring = self._spot_win
                if pos != self._last_pos and mon.contains(*pos):
                    self._last_pos = pos
                    user32.SetWindowRgn(dim, self._hole_region(mon, *pos), True)
                    user32.SetWindowPos(ring, HWND_TOPMOST, pos[0] - RADIUS, pos[1] - RADIUS, 0, 0,
                                        SWP_NOSIZE | SWP_NOACTIVATE)
            except Exception:
                self._follow = None
        if fade < 1.0:
            for s in self._shapes:
                user32.SetLayeredWindowAttributes(s.hwnd, 0, int(s.alpha * fade), LWA_ALPHA)
