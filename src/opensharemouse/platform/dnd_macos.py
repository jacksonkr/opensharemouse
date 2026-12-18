"""macOS: dragging files across to another computer, and back.

Leaving:  Finder (like every Mac app) puts what is being dragged on the
          system's drag pasteboard.  Its change count moves when a drag starts,
          so at the edge we compare it with its value when the button went down.
Arriving: a tiny, almost transparent panel is put under the pointer and
          pressed; the press starts a real dragging session with the received
          files, so they can be dropped anywhere (Finder copies them).
AppKit runs on the main thread (the Dock icon's event loop).
"""

from __future__ import annotations

import logging
from typing import Callable, List, Optional

import objc
from AppKit import (NSURL, NSColor, NSDraggingItem, NSPanel, NSPasteboard, NSScreen, NSView,
                    NSWorkspace)
from Foundation import NSMakeRect
from PyObjCTools import AppHelper

log = logging.getLogger("opensharemouse.dnd")

DRAG_PASTEBOARD = "Apple CFPasteboard drag"     # NSPasteboardNameDrag
PAD = 16
_BORDERLESS, _NONACTIVATING = 0, 1 << 7
_LEVEL = 1000
_BEHAVIOR = 1 | 16 | 64 | 256
_COPY = 1                                        # NSDragOperationCopy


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
            self.owner._begin_session(self, event)
        except Exception:
            log.exception("starting the drag")
            self.owner._close()

    def draggingSession_sourceOperationMaskForDraggingContext_(self, session, context):
        return _COPY

    def draggingSession_endedAtPoint_operation_(self, session, point, operation):
        log.info("Drag finished: %s", "dropped" if operation else "cancelled")
        self.owner._close()


class DragStarter:
    def __init__(self) -> None:
        self._panel = None

    # any thread
    def start(self, paths: List[str], x: float, y: float, press: Callable[[], None]) -> None:
        AppHelper.callAfter(self._show, list(paths), x, y, press)

    # -- main thread ---------------------------------------------------------------
    def _show(self, paths, x, y, press) -> None:
        try:
            self._close()
            self._paths = paths
            main_h = NSScreen.screens()[0].frame().size.height
            frame = NSMakeRect(x - PAD / 2, main_h - y - PAD / 2, PAD, PAD)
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
            press()                       # the press lands on the panel: mouseDown_
        except Exception:
            log.exception("preparing the drag")

    def _begin_session(self, view, event) -> None:
        items = []
        ws = NSWorkspace.sharedWorkspace()
        for i, p in enumerate(self._paths[:50]):
            item = NSDraggingItem.alloc().initWithPasteboardWriter_(NSURL.fileURLWithPath_(p))
            item.setDraggingFrame_contents_(NSMakeRect(4 * i, -4 * i, 48, 48), ws.iconForFile_(p))
            items.append(item)
        view.beginDraggingSessionWithItems_event_source_(items, event, view)

    def _close(self) -> None:
        if self._panel is not None:
            self._panel.orderOut_(None)
            self._panel = None
