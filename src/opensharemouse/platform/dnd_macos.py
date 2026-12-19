"""macOS: dragging files across to another computer, and back.

Leaving:  Finder (like every Mac app) puts what is being dragged on the
          system's drag pasteboard.  Its change count moves when a drag starts,
          so at the edge we compare it with its value when the button went down.
Arriving: a tiny, almost transparent panel is put under the pointer and
          pressed; the press starts a real dragging session with the received
          files, so they can be dropped anywhere.  It copies unless the
          usual keys say otherwise: Cmd moves, Option+Cmd makes an alias
          (Finder would move them out of the temporary folder by default).
AppKit runs on the main thread (the Dock icon's event loop).
"""

from __future__ import annotations

import logging
from typing import Callable, List, Optional

import objc
from AppKit import (NSURL, NSColor, NSDraggingItem, NSEvent, NSPanel, NSPasteboard,
                    NSView, NSWorkspace)
from Foundation import NSMakeRect
from PyObjCTools import AppHelper

log = logging.getLogger("opensharemouse.dnd")

DRAG_PASTEBOARD = "Apple CFPasteboard drag"     # NSPasteboardNameDrag
PAD = 96                  # big enough to still be under the pointer when pressed
START_WAIT = 0.8          # give up if the press hasn't reached our panel by then
_BORDERLESS, _NONACTIVATING = 0, 1 << 7
_LEVEL = 1000
_BEHAVIOR = 1 | 16 | 64 | 256
_COPY, _LINK, _GENERIC, _MOVE = 1, 2, 4, 16        # NSDragOperation...
_CMD, _OPTION = 1 << 20, 1 << 19                   # NSEventModifierFlag...


def _allowed_operation() -> int:
    """Copy, unless Cmd (move) or Option+Cmd (alias) is held right now."""
    flags = int(NSEvent.modifierFlags())
    if flags & _CMD and flags & _OPTION:
        return _LINK
    if flags & _CMD:
        return _MOVE
    return _COPY


def _op_name(operation: int):
    op = int(operation)
    if op & _MOVE:
        return "move"
    if op & _LINK:
        return "link"
    if op & _COPY:
        return "copy"
    return None


class DragPasteboard:
    """Tells whether a file drag started since the button went down."""

    def __init__(self) -> None:
        self._pb = NSPasteboard.pasteboardWithName_(DRAG_PASTEBOARD)
        self._base = self.count()

    def count(self) -> int:
        with objc.autorelease_pool():
            return int(self._pb.changeCount())

    def button_down(self) -> None:
        self._base = self.count()

    def files(self) -> Optional[List[str]]:
        with objc.autorelease_pool():
            if int(self._pb.changeCount()) == self._base:
                return None
            urls = self._pb.readObjectsForClasses_options_(
                [NSURL], {"NSPasteboardURLReadingFileURLsOnlyKey": True})
            paths = [str(u.path()) for u in (urls or []) if u.isFileURL()]
            return paths or None


class OSMDragView(NSView, protocols=[objc.protocolNamed("NSDraggingSource")]):
    def acceptsFirstMouse_(self, event):
        return True

    def mouseDown_(self, event):
        try:
            self.owner._pressed = True
            self.owner._begin_session(self, event)
            self.owner._notify("started")
        except Exception:
            log.exception("starting the drag")
            self.owner._close()

    def draggingSession_sourceOperationMaskForDraggingContext_(self, session, context):
        if self.owner._native:
            return _COPY | _LINK | _GENERIC | _MOVE      # Finder's own rules decide
        try:
            return _allowed_operation()
        except Exception:
            return _COPY

    def draggingSession_endedAtPoint_operation_(self, session, point, operation):
        result = _op_name(operation)
        log.info("Drag finished: %s", {"copy": "copied", "move": "moved",
                                       "link": "alias made"}.get(result, "cancelled"))
        self.owner._close()
        self.owner._finished(result)


class DragStarter:
    def __init__(self) -> None:
        self._panel = None
        self._done = None
        self._native = False
        self._pressed = False

    # any thread
    def start(self, paths: List[str], x: float, y: float, press: Callable[[], None],
              done=None, native: bool = False) -> None:
        """done("copy" | "move" | "link" | None) is called once it's dropped."""
        self._native = native
        AppHelper.callAfter(self._show, list(paths), x, y, press, done)

    # -- main thread ---------------------------------------------------------------
    def _show(self, paths, x, y, press, done=None) -> None:
        try:
            self._close()
            self._paths = paths
            self._done = done
            self._pressed = False
            # where the pointer is now (it may have moved since x, y)
            loc = NSEvent.mouseLocation()
            frame = NSMakeRect(loc.x - PAD / 2, loc.y - PAD / 2, PAD, PAD)
            panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                frame, _BORDERLESS | _NONACTIVATING, 2, False)
            panel.setLevel_(_LEVEL)
            panel.setOpaque_(False)
            # fully transparent windows let clicks through: keep a trace of colour
            panel.setBackgroundColor_(NSColor.colorWithCalibratedWhite_alpha_(0.0, 0.02))
            panel.setCollectionBehavior_(_BEHAVIOR)
            panel.setHidesOnDeactivate_(False)
            view = OSMDragView.alloc().initWithFrame_(NSMakeRect(0, 0, PAD, PAD))
            view.owner = self
            panel.setContentView_(view)
            panel.orderFrontRegardless()
            self._panel = panel
            # let the window server see the panel, then press on it (mouseDown_)
            AppHelper.callLater(0.03, self._press, press)
            AppHelper.callLater(START_WAIT, self._check_started, panel)
        except Exception:
            log.exception("preparing the drag")
            self._close()
            self._finished("failed")

    def _press(self, press) -> None:
        if self._panel is None:
            return
        loc = NSEvent.mouseLocation()               # still right under the pointer
        self._panel.setFrameOrigin_((loc.x - PAD / 2, loc.y - PAD / 2))
        press()

    def _check_started(self, panel) -> None:
        if self._panel is panel and not self._pressed:
            log.warning("The drag didn't start here (the press missed it)")
            self._close()
            self._finished("failed")

    def _begin_session(self, view, event) -> None:
        items = []
        ws = NSWorkspace.sharedWorkspace()
        for i, p in enumerate(self._paths[:50]):
            item = NSDraggingItem.alloc().initWithPasteboardWriter_(NSURL.fileURLWithPath_(p))
            item.setDraggingFrame_contents_(NSMakeRect(4 * i, -4 * i, 48, 48), ws.iconForFile_(p))
            items.append(item)
        view.beginDraggingSessionWithItems_event_source_(items, event, view)

    def _notify(self, what) -> None:
        if self._done:
            try:
                self._done(what)
            except Exception:
                log.exception("drag start")

    def _finished(self, result) -> None:
        done, self._done = self._done, None
        if done:
            try:
                done(result)
            except Exception:
                log.exception("after the drop")

    def _close(self) -> None:
        if self._panel is not None:
            self._panel.orderOut_(None)
            self._panel = None
