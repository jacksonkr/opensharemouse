"""Windows: dragging files across to another computer, and back.

Leaving:  while the pointer pushes against the edge with the button held, a
          tiny, nearly invisible window under it registers as an OLE drop
          target.  If a file drag is in progress, Windows calls DragEnter and
          hands us the data object, from which we read the file list.
Arriving: a tiny window is put under the pointer and pressed; on that press it
          starts a real drag (DoDragDrop) with the received files, so they can
          be dropped anywhere.  Copying is the default (the data object says
          so); Explorer's own keys pick another: Shift moves, Ctrl+Shift or
          Alt makes a shortcut.

All OLE work happens on one thread with its own message loop (OLE requires a
single-threaded apartment).  The COM objects are implemented with ctypes.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
import uuid
from ctypes import wintypes as wt
from typing import List, Optional

log = logging.getLogger("opensharemouse.dnd")

user32 = ctypes.WinDLL("user32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

HRESULT = ctypes.c_long
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

S_OK = 0
E_NOINTERFACE = ctypes.c_long(0x80004002).value
DRAGDROP_S_DROP, DRAGDROP_S_CANCEL, DRAGDROP_S_USEDEFAULTCURSORS = 0x40100, 0x40101, 0x40102
DROPEFFECT_NONE, DROPEFFECT_COPY, DROPEFFECT_MOVE, DROPEFFECT_LINK = 0, 1, 2, 4
MK_LBUTTON = 0x1
CF_HDROP = 15
TYMED_HGLOBAL = 1
DVASPECT_CONTENT = 1

GMEM_MOVEABLE = 0x2
WM_TIMER, WM_LBUTTONDOWN, WM_APP = 0x0113, 0x0201, 0x8000
WM_PROBE, WM_HIDE, WM_START = WM_APP + 1, WM_APP + 2, WM_APP + 3
WS_POPUP = 0x80000000
WS_EX_LAYERED, WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x8, 0x80, 0x08000000
LWA_ALPHA = 0x2
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST = wt.HWND(-1)
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x10, 0x40
MOUSEEVENTF_LEFTDOWN = 0x2
PAD = 40                 # size of our helper window, in pixels
START_WAIT_MS = 800      # give up if the press hasn't reached the pad by then
PROBE_IDLE = 0.4         # hide the probe once the pointer stops pushing for this long
WIGGLE_EVERY = 0.3       # look again this often while no files have been seen


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> GUID:
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


IID_IUnknown = _guid("00000000-0000-0000-C000-000000000046")
IID_IDataObject = _guid("0000010e-0000-0000-C000-000000000046")
IID_IDropSource = _guid("00000121-0000-0000-C000-000000000046")
IID_IDropTarget = _guid("00000122-0000-0000-C000-000000000046")


class FORMATETC(ctypes.Structure):
    _fields_ = [("cfFormat", wt.WORD), ("ptd", ctypes.c_void_p), ("dwAspect", wt.DWORD),
                ("lindex", wt.LONG), ("tymed", wt.DWORD)]


class STGMEDIUM(ctypes.Structure):
    _fields_ = [("tymed", wt.DWORD), ("hGlobal", ctypes.c_void_p),
                ("pUnkForRelease", ctypes.c_void_p)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


def _sig(fn, argtypes, restype=wt.BOOL):
    fn.argtypes = argtypes
    fn.restype = restype


_sig(ole32.OleInitialize, [ctypes.c_void_p], HRESULT)
_sig(ole32.RegisterDragDrop, [wt.HWND, ctypes.c_void_p], HRESULT)
_sig(ole32.DoDragDrop, [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)],
     HRESULT)
_sig(ole32.ReleaseStgMedium, [ctypes.POINTER(STGMEDIUM)], None)
_sig(ole32.CoTaskMemFree, [ctypes.c_void_p], None)
_sig(shell32.SHParseDisplayName, [wt.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                  wt.ULONG, ctypes.c_void_p], HRESULT)
_sig(shell32.ILFindLastID, [ctypes.c_void_p], ctypes.c_void_p)
_sig(shell32.SHCreateDataObject, [ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                  ctypes.c_void_p, ctypes.POINTER(GUID),
                                  ctypes.POINTER(ctypes.c_void_p)], HRESULT)
_sig(shell32.DragQueryFileW, [ctypes.c_void_p, wt.UINT, wt.LPWSTR, wt.UINT], wt.UINT)
_sig(user32.RegisterClassExW, [ctypes.POINTER(WNDCLASSEXW)], wt.ATOM)
_sig(user32.CreateWindowExW, [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU,
                              wt.HINSTANCE, wt.LPVOID], wt.HWND)
_sig(user32.DefWindowProcW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], LRESULT)
_sig(user32.PostMessageW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM])
_sig(user32.GetMessageW, [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT], ctypes.c_int)
_sig(user32.TranslateMessage, [ctypes.POINTER(wt.MSG)])
_sig(user32.DispatchMessageW, [ctypes.POINTER(wt.MSG)], LRESULT)
_sig(user32.SetLayeredWindowAttributes, [wt.HWND, wt.COLORREF, wt.BYTE, wt.DWORD])
_sig(user32.ShowWindow, [wt.HWND, ctypes.c_int])
_sig(user32.SetWindowPos, [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, wt.UINT])
_sig(user32.SetTimer, [wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID], ctypes.c_size_t)
_sig(user32.ReleaseCapture, [])
_sig(user32.SetCursorPos, [ctypes.c_int, ctypes.c_int])
_sig(user32.GetCursorPos, [ctypes.POINTER(wt.POINT)])
_sig(user32.KillTimer, [wt.HWND, ctypes.c_size_t])
_sig(user32.RegisterClipboardFormatW, [wt.LPCWSTR], wt.UINT)
_sig(kernel32.GlobalAlloc, [wt.UINT, ctypes.c_size_t], ctypes.c_void_p)
_sig(kernel32.GlobalLock, [ctypes.c_void_p], ctypes.c_void_p)
_sig(kernel32.GlobalUnlock, [ctypes.c_void_p])
_sig(kernel32.GlobalFree, [ctypes.c_void_p], ctypes.c_void_p)
_sig(user32.mouse_event, [wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t], None)
_sig(kernel32.GetModuleHandleW, [wt.LPCWSTR], wt.HMODULE)

_QI = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(GUID),
                         ctypes.POINTER(ctypes.c_void_p))
_REF = ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)
# IDropTarget (POINTL is 8 bytes, passed by value like a 64-bit integer on x64)
_DRAG_ENTER = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
                                 ctypes.c_uint64, ctypes.POINTER(wt.DWORD))
_DRAG_OVER = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, wt.DWORD, ctypes.c_uint64,
                                ctypes.POINTER(wt.DWORD))
_DRAG_LEAVE = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p)
# IDropSource
_QUERY_CONTINUE = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, wt.BOOL, wt.DWORD)
_FEEDBACK = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, wt.DWORD)
# IDataObject::GetData / IUnknown::Release, called on objects Windows gives us
_GET_DATA = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(FORMATETC),
                               ctypes.POINTER(STGMEDIUM))
_SET_DATA = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(FORMATETC),
                               ctypes.POINTER(STGMEDIUM), wt.BOOL)


class _Com:
    """A minimal COM object implemented in Python: a vtable of callbacks.
    The Python object must outlive every use Windows makes of it, so we keep
    ours for the life of the program (and ignore the reference count)."""

    def __init__(self, iid: GUID, methods: list):
        self._iids = (bytes(IID_IUnknown), bytes(iid))
        self._funcs = [_QI(self._qi), _REF(lambda this: 2), _REF(lambda this: 1)] + methods
        self._vtbl = (ctypes.c_void_p * len(self._funcs))(
            *[ctypes.cast(f, ctypes.c_void_p) for f in self._funcs])
        self._obj = (ctypes.c_void_p * 1)(ctypes.addressof(self._vtbl))
        self.ptr = ctypes.addressof(self._obj)

    def _qi(self, this, riid, ppv):
        if bytes(riid.contents) in self._iids:
            ppv[0] = this
            return S_OK
        ppv[0] = None
        return E_NOINTERFACE


def _vcall(obj: int, index: int, functype):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return functype(vtbl[index])


def _release(obj) -> None:
    if obj:
        _vcall(obj, 2, _REF)(obj)


def _files_from(data_object: int) -> Optional[List[str]]:
    fmt = FORMATETC(CF_HDROP, None, DVASPECT_CONTENT, -1, TYMED_HGLOBAL)
    med = STGMEDIUM()
    if _vcall(data_object, 3, _GET_DATA)(data_object, ctypes.byref(fmt), ctypes.byref(med)) != S_OK:
        return None
    try:
        out = []
        for i in range(shell32.DragQueryFileW(med.hGlobal, 0xFFFFFFFF, None, 0)):
            n = shell32.DragQueryFileW(med.hGlobal, i, None, 0)
            buf = ctypes.create_unicode_buffer(n + 1)
            shell32.DragQueryFileW(med.hGlobal, i, buf, n + 1)
            out.append(buf.value)
        return out or None
    finally:
        ole32.ReleaseStgMedium(ctypes.byref(med))


def _get_dword(data_object: int, name: str) -> Optional[int]:
    fmt = FORMATETC(user32.RegisterClipboardFormatW(name), None, DVASPECT_CONTENT, -1,
                    TYMED_HGLOBAL)
    med = STGMEDIUM()
    if _vcall(data_object, 3, _GET_DATA)(data_object, ctypes.byref(fmt), ctypes.byref(med)) != S_OK:
        return None
    try:
        p = kernel32.GlobalLock(med.hGlobal)
        if not p:
            return None
        try:
            return ctypes.c_uint32.from_address(p).value
        finally:
            kernel32.GlobalUnlock(med.hGlobal)
    finally:
        ole32.ReleaseStgMedium(ctypes.byref(med))


def _set_dword(data_object: int, name: str, value: int) -> bool:
    h = kernel32.GlobalAlloc(GMEM_MOVEABLE, 4)
    if not h:
        return False
    p = kernel32.GlobalLock(h)
    ctypes.c_uint32.from_address(p).value = value
    kernel32.GlobalUnlock(h)
    fmt = FORMATETC(user32.RegisterClipboardFormatW(name), None, DVASPECT_CONTENT, -1,
                    TYMED_HGLOBAL)
    med = STGMEDIUM(TYMED_HGLOBAL, h, None)
    if _vcall(data_object, 7, _SET_DATA)(data_object, ctypes.byref(fmt), ctypes.byref(med),
                                         True) != S_OK:
        kernel32.GlobalFree(h)
        return False
    return True


def _effect_name(hr: int, effect: int, data_object: int) -> Optional[str]:
    """What the drop did.  An "optimized" move (same drive) reports no effect
    but leaves a note on the data object."""
    if hr != DRAGDROP_S_DROP:
        return None
    for name in ("Logical Performed DropEffect", "Performed DropEffect"):
        v = _get_dword(data_object, name)
        if v:
            effect = v
            break
    if effect & DROPEFFECT_MOVE:
        return "move"
    if effect & DROPEFFECT_LINK:
        return "link"
    if effect & DROPEFFECT_COPY:
        return "copy"
    return None


def _data_object(paths: List[str]) -> Optional[int]:
    """The shell's own data object for files (what Explorer uses)."""
    folder = os.path.dirname(paths[0])
    pidls = []
    try:
        pf = ctypes.c_void_p()
        if shell32.SHParseDisplayName(folder, None, ctypes.byref(pf), 0, None) != S_OK:
            return None
        pidls.append(pf)
        children = []
        for p in paths:
            pidl = ctypes.c_void_p()
            if shell32.SHParseDisplayName(p, None, ctypes.byref(pidl), 0, None) != S_OK:
                return None
            pidls.append(pidl)
            children.append(shell32.ILFindLastID(pidl))
        arr = (ctypes.c_void_p * len(children))(*children)
        out = ctypes.c_void_p()
        hr = shell32.SHCreateDataObject(pf, len(children), arr, None,
                                        ctypes.byref(IID_IDataObject), ctypes.byref(out))
        return out.value if hr == S_OK else None
    finally:
        for p in pidls:
            ole32.CoTaskMemFree(p)


class DragDrop:
    def __init__(self, magic: int):
        self._magic = magic
        self._ready = threading.Event()
        self._hwnd = None
        self._mode: Optional[str] = None       # "probe" | "pad" | None
        self._probe_files: Optional[List[str]] = None
        self._probe_seen = 0.0
        self._probe_at = (0, 0)
        self._paths: List[str] = []
        self._done = None
        self._native = False
        self._wiggled = 0.0
        self._thread = threading.Thread(target=self._run, name="osm-dnd", daemon=True)
        self._thread.start()
        self._ready.wait(3)

    # -- any thread ----------------------------------------------------------------
    def probe(self, x: int, y: int) -> Optional[List[str]]:
        """Called while the pointer pushes against an edge with the button held.
        Returns the dragged files once Windows has shown them to us."""
        if not self._hwnd:
            return None
        self._probe_seen = time.monotonic()
        if self._mode == "probe" and self._probe_files:
            return list(self._probe_files)
        if self._mode is None:
            self._probe_at = (int(x), int(y))
            self._mode = "probe"
            user32.PostMessageW(self._hwnd, WM_PROBE, 0, 0)
        return None

    def hide(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_HIDE, 0, 0)

    def start(self, paths: List[str], x: float, y: float, done=None, native=False) -> None:
        """Begin dragging `paths` from (x, y): the button is pressed for it.
        done("copy" | "move" | "link" | None) is called when it's dropped."""
        if not self._hwnd:
            return
        self._paths = list(paths)
        self._done = done
        self._native = native
        self._probe_at = (int(x), int(y))
        user32.PostMessageW(self._hwnd, WM_START, 0, 0)

    # -- OLE thread ----------------------------------------------------------------
    def _run(self) -> None:
        try:
            ole32.OleInitialize(None)
            hinst = kernel32.GetModuleHandleW(None)
            self._proc = WNDPROC(self._wndproc)
            wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._proc,
                             hInstance=hinst, lpszClassName="OSMDragDrop")
            user32.RegisterClassExW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                "OSMDragDrop", None, WS_POPUP, 0, 0, PAD, PAD, None, None, hinst, None)
            user32.SetLayeredWindowAttributes(hwnd, 0, 1, LWA_ALPHA)   # nearly invisible
            self._target = _Com(IID_IDropTarget, [
                _DRAG_ENTER(self._drag_enter), _DRAG_OVER(self._drag_over),
                _DRAG_LEAVE(self._drag_leave), _DRAG_ENTER(self._drop)])
            self._source = _Com(IID_IDropSource, [
                _QUERY_CONTINUE(self._query_continue), _FEEDBACK(lambda this, eff:
                                                                 DRAGDROP_S_USEDEFAULTCURSORS)])
            hr = ole32.RegisterDragDrop(hwnd, self._target.ptr)
            if hr != S_OK:
                log.warning("Drag & drop unavailable (RegisterDragDrop: %#x)", hr & 0xFFFFFFFF)
            self._hwnd = hwnd
        except Exception:
            log.exception("drag & drop setup failed")
        finally:
            self._ready.set()
        if not self._hwnd:
            return
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _place(self) -> None:
        x, y = self._probe_at
        user32.SetWindowPos(self._hwnd, HWND_TOPMOST, x - PAD // 2, y - PAD // 2, PAD, PAD,
                            SWP_NOACTIVATE | SWP_SHOWWINDOW)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_PROBE:
                self._probe_files = None
                self._place()
                user32.SetTimer(hwnd, 1, 100, None)
                self._wiggle()
                return 0
            if msg == WM_TIMER and wparam == 2:
                user32.KillTimer(hwnd, 2)
                if self._mode == "pad":
                    log.warning("The drag didn't start here (the press missed it)")
                    self._hide_now()
                    done, self._done = self._done, None
                    if done:
                        done("failed")
                return 0
            if msg == WM_TIMER:
                if self._mode == "probe":
                    now = time.monotonic()
                    if now - self._probe_seen > PROBE_IDLE:
                        self._hide_now()
                    elif not self._probe_files and now - self._wiggled > WIGGLE_EVERY:
                        self._wiggle()
                return 0
            if msg == WM_HIDE:
                self._hide_now()
                return 0
            if msg == WM_START:
                self._mode = "pad"
                pt = wt.POINT()                    # where the pointer is now
                if user32.GetCursorPos(ctypes.byref(pt)):
                    self._probe_at = (pt.x, pt.y)
                self._place()
                user32.SetTimer(hwnd, 2, START_WAIT_MS, None)
                user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, self._magic)
                return 0
            if msg == WM_LBUTTONDOWN and self._mode == "pad":
                user32.KillTimer(hwnd, 2)
                user32.ShowWindow(hwnd, SW_HIDE)
                if self._done:
                    try:
                        self._done("started")
                    except Exception:
                        log.exception("drag start")
                user32.ReleaseCapture()
                done, self._done = self._done, None
                self._mode = None
                self._drag(self._paths, done, self._native)
                return 0
        except Exception:
            log.exception("drag & drop")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _wiggle(self) -> None:
        """The drag loop only looks for a new drop target when the pointer
        really moves, and against the screen edge it can't: step it a pixel
        each way and back (whichever ways the edge allows).  SetCursorPos
        isn't seen by input hooks, so this isn't mistaken for the user."""
        self._wiggled = time.monotonic()
        x, y = self._probe_at
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            user32.SetCursorPos(x + dx, y + dy)
        user32.SetCursorPos(x, y)

    def _hide_now(self) -> None:
        user32.ShowWindow(self._hwnd, SW_HIDE)
        self._mode = None
        self._probe_files = None

    def _drag(self, paths: List[str], done, native: bool = False) -> None:
        obj = _data_object(paths)
        if not obj:
            log.warning("Could not start dragging %s", paths)
            return
        result = None
        try:
            # copy unless the user's keys say otherwise (Explorer would move
            # files out of the temporary folder by default: same drive)
            if not native:
                _set_dword(obj, "Preferred DropEffect", DROPEFFECT_COPY)
            effect = wt.DWORD()
            hr = ole32.DoDragDrop(obj, self._source.ptr,
                                  DROPEFFECT_COPY | DROPEFFECT_MOVE | DROPEFFECT_LINK,
                                  ctypes.byref(effect))
            result = _effect_name(hr & 0xFFFFFFFF, effect.value, obj)
            log.info("Drag finished: %s", {"copy": "copied", "move": "moved",
                                           "link": "shortcut made"}.get(result, "cancelled"))
        finally:
            _release(obj)
            if done:
                try:
                    done(result)
                except Exception:
                    log.exception("after the drop")

    # IDropTarget: we only look; nothing is ever dropped on us
    def _drag_enter(self, this, data_object, keys, pt, effect):
        try:
            files = _files_from(data_object) if data_object else None
            if files and self._mode == "probe":
                self._probe_files = files
        except Exception:
            log.exception("reading dragged files")
        effect[0] = DROPEFFECT_COPY if self._probe_files else DROPEFFECT_NONE
        return S_OK

    def _drag_over(self, this, keys, pt, effect):
        effect[0] = DROPEFFECT_COPY if self._probe_files else DROPEFFECT_NONE
        return S_OK

    def _drag_leave(self, this):
        return S_OK

    def _drop(self, this, data_object, keys, pt, effect):
        effect[0] = DROPEFFECT_NONE            # a cancelled drag ends here: do nothing
        return S_OK

    # IDropSource
    def _query_continue(self, this, escape, keys):
        if escape:
            return DRAGDROP_S_CANCEL
        if not keys & MK_LBUTTON:
            return DRAGDROP_S_DROP
        return S_OK
