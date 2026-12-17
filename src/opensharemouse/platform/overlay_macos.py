"""macOS: "where is my pointer?" highlight.

Borderless, transparent, click-through windows above everything (including
full-screen apps):
  - the display with the pointer is dimmed except for a circle around it,
    with a yellow ring that follows the pointer
  - every other display shows a big yellow arrow pointing toward the pointer
AppKit must be used on the main thread: the Dock icon's event loop runs there
(without it, e.g. with --no-tray, the highlight is simply not shown).
"""

from __future__ import annotations

import logging
import math
import time

from AppKit import (NSBackingStoreBuffered, NSBezierPath, NSColor, NSScreen, NSView,
                    NSWindow)
from Foundation import NSMakeRect, NSObject, NSTimer
from PyObjCTools import AppHelper

log = logging.getLogger("opensharemouse.overlay")

DURATION = 1.0
FADE = 0.3
TICK = 0.015
RADIUS = 110
RING = 9
DIM = 0.47
ARROW_BOX = 240
_ARROW = [(-90, -30), (15, -30), (15, -78), (100, 0), (15, 78), (15, 30), (-90, 30)]

_BORDERLESS = 0
_LEVEL = 1000                      # NSScreenSaverWindowLevel
# canJoinAllSpaces | stationary | ignoresCycle | fullScreenAuxiliary
_BEHAVIOR = 1 | 16 | 64 | 256


def _yellow():
    return NSColor.colorWithCalibratedRed_green_blue_alpha_(1.0, 0.8, 0.0, 0.95)


class OSMSpotView(NSView):
    """Dims its whole area except a circle at self.hole (view coords, y down)."""

    def isFlipped(self):
        return True

    def drawRect_(self, rect):
        hx, hy = self.hole
        circle = NSMakeRect(hx - RADIUS, hy - RADIUS, 2 * RADIUS, 2 * RADIUS)
        path = NSBezierPath.bezierPathWithRect_(self.bounds())
        path.appendBezierPathWithOvalInRect_(circle)
        path.setWindingRule_(1)                      # even-odd: the circle is a hole
        NSColor.colorWithCalibratedWhite_alpha_(0.0, DIM).set()
        path.fill()
        ring = NSBezierPath.bezierPathWithOvalInRect_(
            NSMakeRect(hx - RADIUS + RING / 2, hy - RADIUS + RING / 2,
                       2 * RADIUS - RING, 2 * RADIUS - RING))
        ring.setLineWidth_(RING)
        _yellow().set()
        ring.stroke()


class OSMArrowView(NSView):
    """A big arrow at the centre, pointing at angle self.angle (radians, y down)."""

    def isFlipped(self):
        return True

    def drawRect_(self, rect):
        b = self.bounds()
        cx, cy = b.size.width / 2, b.size.height / 2
        ca, sa = math.cos(self.angle), math.sin(self.angle)
        path = NSBezierPath.bezierPath()
        for i, (x, y) in enumerate(_ARROW):
            p = (cx + x * ca - y * sa, cy + x * sa + y * ca)
            if i == 0:
                path.moveToPoint_(p)
            else:
                path.lineToPoint_(p)
        path.closePath()
        _yellow().set()
        path.fill()
        NSColor.colorWithCalibratedWhite_alpha_(0.0, 0.6).set()
        path.setLineWidth_(2.0)
        path.stroke()


class OSMOverlayTicker(NSObject):
    def tick_(self, timer):
        try:
            self.owner._tick()
        except Exception:
            log.exception("overlay")


class Overlay:
    def __init__(self) -> None:
        self._windows = []
        self._spot = None            # (window, view, monitor rect)
        self._follow = None
        self._timer = None
        self._start = 0.0
        self._ticker = OSMOverlayTicker.alloc().init()
        self._ticker.owner = self

    # called from any thread
    def show(self, spot, arrows, follow, screens) -> None:
        screens = list(screens)
        AppHelper.callAfter(self._begin, spot, arrows, follow, screens)

    # -- main thread -------------------------------------------------------------
    @staticmethod
    def _frame(r):
        """Quartz rect (origin top-left of the main display) -> Cocoa frame."""
        main_h = NSScreen.screens()[0].frame().size.height
        return NSMakeRect(r.x, main_h - (r.y + r.h), r.w, r.h)

    def _window(self, frame, view):
        w = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            frame, _BORDERLESS, NSBackingStoreBuffered, False)
        w.setOpaque_(False)
        w.setBackgroundColor_(NSColor.clearColor())
        w.setHasShadow_(False)
        w.setIgnoresMouseEvents_(True)
        w.setLevel_(_LEVEL)
        w.setCollectionBehavior_(_BEHAVIOR)
        w.setReleasedWhenClosed_(False)
        view.setFrame_(NSMakeRect(0, 0, frame.size.width, frame.size.height))
        w.setContentView_(view)
        w.orderFrontRegardless()
        self._windows.append(w)
        return w

    def _clear(self) -> None:
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None
        for w in self._windows:
            w.orderOut_(None)
        self._windows = []
        self._spot = None
        self._follow = None

    def _begin(self, spot, arrows, follow, screens) -> None:
        try:
            self._clear()
            if spot:
                px, py = spot
                mon = next((r for r in screens if r.contains(px, py)), None)
                if mon is not None:
                    view = OSMSpotView.alloc().initWithFrame_(NSMakeRect(0, 0, mon.w, mon.h))
                    view.hole = (px - mon.x, py - mon.y)
                    self._spot = (self._window(self._frame(mon), view), view, mon)
                    self._follow = follow
            for r, (tx, ty) in arrows:
                cx, cy = r.x + r.w / 2, r.y + r.h / 2
                box = type(r)(cx - ARROW_BOX / 2, cy - ARROW_BOX / 2, ARROW_BOX, ARROW_BOX)
                view = OSMArrowView.alloc().initWithFrame_(NSMakeRect(0, 0, ARROW_BOX, ARROW_BOX))
                view.angle = math.atan2(ty - cy, tx - cx)
                self._window(self._frame(box), view)
            self._start = time.monotonic()
            if self._windows:
                self._timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                    TICK, self._ticker, "tick:", None, True)
        except Exception:
            log.exception("showing the pointer highlight")
            self._clear()

    def _tick(self) -> None:
        t = time.monotonic() - self._start
        if t >= DURATION:
            self._clear()
            return
        if self._follow and self._spot:
            try:
                px, py = self._follow()
                _w, view, mon = self._spot
                hole = (px - mon.x, py - mon.y)
                if hole != view.hole and mon.contains(px, py):
                    view.hole = hole
                    view.setNeedsDisplay_(True)
            except Exception:
                self._follow = None
        fade = min(1.0, (DURATION - t) / FADE)
        if fade < 1.0:
            for w in self._windows:
                w.setAlphaValue_(fade)

