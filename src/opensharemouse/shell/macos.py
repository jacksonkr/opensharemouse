"""macOS menu bar icon (no Dock icon) with a menu. Runs the AppKit event loop on
the main thread."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Dict, Optional

import objc
from AppKit import (NSApplication, NSApplicationActivationPolicyAccessory, NSEvent, NSImage,
                    NSMenu, NSMenuItem, NSObject, NSStatusBar, NSTimer)
from Foundation import NSBundle

NSEventTypeApplicationDefined = 15

from .base import Shell

log = logging.getLogger("opensharemouse.menubar")

NSVariableStatusItemLength = -1
ICON_PT = 16                      # menu bar icon size, in points
ITEM_PT = 22                      # its slot: narrow, so it still fits beside a notch
NSImageOnly, NSImageLeft = 1, 2

NSTerminateCancel = 0


class _Delegate(NSObject):
    def init(self):
        self = objc.super(_Delegate, self).init()
        if self is None:
            return None
        self.shell = None
        self.done = None
        self.menu = None
        return self

    def applicationDidFinishLaunching_(self, note):
        try:
            self.shell._make_bar_item()
        except Exception:
            log.exception("menu bar icon")

    # Cmd+Q or logging out: shut down cleanly through our own path
    def applicationShouldTerminate_(self, app):
        self.shell.quit()
        return NSTerminateCancel

    def openUI_(self, sender):
        self.shell.open_ui()

    def goHome_(self, sender):
        self.shell.go_home()

    def restart_(self, sender):
        self.shell.restart()

    def donate_(self, sender):
        self.shell.donate()

    def where_(self, timer):
        """Say where the menu bar icon ended up (a full menu bar on a Mac with a
        notch hides the icons that don't fit)."""
        try:
            item = self.shell._bar_item
            win = item.button().window() if item.button() is not None else None
            if win is None:
                log.info("Menu bar icon: not placed")
                return
            f = win.frame()
            scr = win.screen()
            log.info("Menu bar icon at x=%.0f (width %.0f) on a %.0f-wide screen; visible=%s",
                     f.origin.x, f.size.width, scr.frame().size.width if scr else -1,
                     bool(item.isVisible()) and bool(win.isVisible()))
        except Exception:
            log.exception("menu bar icon")

    def quit_(self, sender):
        self.shell.quit()

    def tick_(self, timer):
        try:
            if self.done.is_set():
                timer.invalidate()
                _stop_app()
                return
            self.shell._update()
        except Exception:
            log.exception("menu bar update")


def _stop_app() -> None:
    """End NSApp.run(). stop: only takes effect after one more event arrives,
    so post a dummy one. (Not terminate:, which we cancel on purpose.)"""
    app = NSApplication.sharedApplication()
    app.stop_(None)
    event = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
        NSEventTypeApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0)
    app.postEvent_atStart_(event, True)


class MacShell(Shell):
    def __init__(self, icon_dir: Path, **kw):
        super().__init__(**kw)
        self.icon_dir = icon_dir
        self._images: Dict[str, object] = {}
        self._state: Optional[str] = None
        self._status_item = None
        self._bar_item = None
        self._app = None

    def _make_menu(self, delegate) -> NSMenu:
        menu = NSMenu.alloc().init()
        self._status_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("", None, "")
        self._status_item.setEnabled_(False)
        menu.addItem_(self._status_item)
        menu.addItem_(NSMenuItem.separatorItem())
        for title, sel in (("Display Manager & Settings…", "openUI:"),
                           ("Bring pointer here", "goHome:"),
                           ("Restart", "restart:"),
                           (None, None),
                           ("Buy me a coffee", "donate:"),
                           ("Quit OpenShareMouse", "quit:")):
            if title is None:
                menu.addItem_(NSMenuItem.separatorItem())
                continue
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, sel, "")
            item.setTarget_(delegate)
            menu.addItem_(item)
        return menu

    def _make_bar_item(self) -> None:
        if self._bar_item is not None:
            return
        self._bar_item = NSStatusBar.systemStatusBar().statusItemWithLength_(ITEM_PT)
        self._bar_item.setMenu_(self._delegate.menu)
        self._bar_item.setVisible_(True)
        btn = self._bar_item.button()
        if btn is not None:
            btn.setImagePosition_(NSImageOnly)
        self._state = None
        self._update()
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            3.0, self._delegate, "where:", None, False)

    def _update(self) -> None:
        state, tip = self.status()
        if self._status_item is not None:
            self._status_item.setTitle_(tip.split("\n")[0])
        button = self._bar_item.button() if self._bar_item is not None else None
        if button is None:
            return
        # a file copy in progress shows its percentage next to the icon
        extra = tip.split("\n")[1] if "\n" in tip else ""
        badge = extra.rsplit(" ", 1)[-1] if extra.startswith("Receiving") else ""
        if badge != getattr(self, "_badge", ""):
            self._badge = badge
            # widen only while a percentage is showing
            self._bar_item.setLength_(NSVariableStatusItemLength if badge else ITEM_PT)
            button.setImagePosition_(NSImageLeft if badge else NSImageOnly)
            button.setTitle_(f" {badge}" if badge else "")
        if tip != getattr(self, "_tip", None):
            self._tip = tip
            button.setToolTip_(tip)
        if state != self._state and state in self._images:
            button.setImage_(self._images[state])
            self._state = state

    def run(self, done: threading.Event) -> None:
        from .. import icons
        try:
            info = NSBundle.mainBundle().infoDictionary()
            info["CFBundleName"] = "OpenShareMouse"
        except Exception:
            pass
        app = NSApplication.sharedApplication()
        # a menu bar app: no Dock icon, no app menu
        app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        self._app = app
        for state in icons.STATES:
            path = icons.icon_file(self.icon_dir, state, "png")
            img = NSImage.alloc().initWithContentsOfFile_(str(path))
            if img is not None:
                img.setSize_((ICON_PT, ICON_PT))
                self._images[state] = img
        delegate = _Delegate.alloc().init()
        delegate.shell = self
        delegate.done = done
        delegate.menu = self._make_menu(delegate)
        app.setDelegate_(delegate)
        self._delegate = delegate  # keep alive
        # the menu bar icon is made once the app has finished launching
        # (applicationDidFinishLaunching_): made earlier, macOS may never show it
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.5, delegate, "tick:", None, True)
        # The timer runs Python on the main thread every 0.5 s, which also lets
        # Ctrl+C / SIGTERM handlers run; they set `done`, and tick_ stops the loop.
        while not done.is_set():
            app.run()
