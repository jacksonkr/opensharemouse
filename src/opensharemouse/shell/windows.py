"""Windows notification-area (tray) icon with a menu. Pure ctypes."""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes as wt
from pathlib import Path
from typing import Dict, Optional

from .base import Shell

log = logging.getLogger("opensharemouse.tray")

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_DESTROY, WM_CLOSE, WM_TIMER, WM_COMMAND, WM_NULL = 0x0002, 0x0010, 0x0113, 0x0111, 0x0000
WM_LBUTTONUP, WM_RBUTTONUP, WM_LBUTTONDBLCLK = 0x0202, 0x0205, 0x0203
WM_TRAY = 0x8000 + 10
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
SM_CXSMICON = 49
MF_STRING, MF_SEPARATOR, MF_GRAYED = 0x0, 0x800, 0x1
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x2, 0x100, 0x80

CMD_OPEN, CMD_HOME, CMD_RESTART, CMD_QUIT, CMD_DONATE = 1, 2, 3, 4, 5


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT),
                ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON),
                ("szTip", wt.WCHAR * 128), ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
                ("szInfo", wt.WCHAR * 256), ("uVersion", wt.UINT),
                ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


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
_sig(user32.PostQuitMessage, [ctypes.c_int], None)
_sig(user32.GetMessageW, [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT], ctypes.c_int)
_sig(user32.TranslateMessage, [ctypes.POINTER(wt.MSG)])
_sig(user32.DispatchMessageW, [ctypes.POINTER(wt.MSG)], LRESULT)
_sig(user32.SetTimer, [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID], ctypes.c_size_t)
_sig(user32.RegisterWindowMessageW, [wt.LPCWSTR], wt.UINT)
_sig(user32.LoadImageW, [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT],
     wt.HANDLE)
_sig(user32.GetSystemMetrics, [ctypes.c_int], ctypes.c_int)
_sig(user32.CreatePopupMenu, [], wt.HMENU)
_sig(user32.AppendMenuW, [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR])
_sig(user32.TrackPopupMenu, [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             wt.HWND, wt.LPVOID], ctypes.c_int)
_sig(user32.DestroyMenu, [wt.HMENU])
_sig(user32.SetForegroundWindow, [wt.HWND])
_sig(user32.GetCursorPos, [ctypes.POINTER(wt.POINT)])
_sig(shell32.Shell_NotifyIconW, [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)])
_sig(kernel32.GetModuleHandleW, [wt.LPCWSTR], wt.HMODULE)


class WindowsShell(Shell):
    def __init__(self, icon_dir: Path, **kw):
        super().__init__(**kw)
        self.icon_dir = icon_dir
        self._hwnd = None
        self._icons: Dict[str, int] = {}
        self._state: Optional[str] = None
        self._tip = ""
        self._thread: Optional[threading.Thread] = None
        self._proc = WNDPROC(self._wndproc)  # keep a reference
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

    # -- Shell API -----------------------------------------------------------
    def run(self, done: threading.Event) -> None:
        self._thread = threading.Thread(target=self._loop, name="osm-tray", daemon=True)
        self._thread.start()
        while not done.wait(0.5):
            pass
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        self._thread.join(2)

    # -- window / message loop ----------------------------------------------
    def _loop(self) -> None:
        from .. import icons
        try:
            size = user32.GetSystemMetrics(SM_CXSMICON) or 16
            for state in icons.STATES:
                path = icons.icon_file(self.icon_dir, state, "ico")
                h = user32.LoadImageW(None, str(path), IMAGE_ICON, size, size, LR_LOADFROMFILE)
                if h:
                    self._icons[state] = h
        except Exception:
            log.exception("loading tray icons")
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = "OpenShareMouseTray"
        user32.RegisterClassExW(ctypes.byref(wc))
        self._hwnd = user32.CreateWindowExW(0, "OpenShareMouseTray", "OpenShareMouse", 0,
                                            0, 0, 0, 0, None, None, hinst, None)
        if not self._hwnd:
            log.warning("tray icon unavailable (error %d)", ctypes.get_last_error())
            return
        self._update(force=True)
        user32.SetTimer(self._hwnd, 1, 1000, None)
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        return nid

    def _update(self, force: bool = False) -> None:
        state, tip = self.status()
        if not force and state == self._state and tip == self._tip:
            return
        nid = self._nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._icons.get(state)
        nid.szTip = tip[:127]
        if force or self._state is None:
            if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        else:
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        self._state, self._tip = state, tip

    def _menu(self) -> None:
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, self._tip.split("\n")[0])
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, "Display Manager && Settings…")
        user32.AppendMenuW(menu, MF_STRING, CMD_HOME, "Bring pointer here")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_RESTART, "Restart")
        user32.AppendMenuW(menu, MF_STRING, CMD_DONATE, "Buy me a coffee")
        user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "Quit OpenShareMouse")
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self._hwnd)
        cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                    pt.x, pt.y, 0, self._hwnd, None)
        user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        self._command(cmd)

    def _command(self, cmd: int) -> None:
        actions = {CMD_OPEN: self.open_ui, CMD_HOME: self.go_home,
                   CMD_RESTART: self.restart, CMD_QUIT: self.quit,
                   CMD_DONATE: self.donate}
        fn = actions.get(cmd)
        if fn:
            try:
                fn()
            except Exception:
                log.exception("tray command")

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.open_ui()
                elif event == WM_RBUTTONUP:
                    self._menu()
                return 0
            if msg == WM_TIMER:
                self._update()
                return 0
            if msg == self._taskbar_created:  # Explorer restarted
                self._update(force=True)
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("tray window")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
