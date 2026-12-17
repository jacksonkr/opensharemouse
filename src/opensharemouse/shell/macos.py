"""macOS Dock icon with a menu. Runs the AppKit event loop on the main thread."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Dict, Optional

import objc
from AppKit import (NSApplication, NSApplicationActivationPolicyRegular, NSEvent, NSImage,
                    NSMenu, NSMenuItem, NSObject, NSTimer)
from Foundation import NSBundle

NSEventTypeApplicationDefined = 15

from .base import Shell

log = logging.getLogger("opensharemouse.dock")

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

    # Dock icon clicked
    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, flag):
        self.shell.open_ui()
        return False

    def applicationDockMenu_(self, app):
        return self.menu

    # "Quit" from the Dock menu / Cmd+Q: shut down cleanly through our own path
    def applicationShouldTerminate_(self, app):
        self.shell.quit()
        return NSTerminateCancel

    def openUI_(self, sender):
        self.shell.open_ui()

    def goHome_(self, sender):
        self.shell.go_home()

    def restart_(self, sender):
        self.shell.restart()

    def tick_(self, timer):
        try:
            if self.done.is_set():
                timer.invalidate()
                _stop_app()
                return
            self.shell._update()
        except Exception:
            log.exception("dock update")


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
        self._app = None

    def _make_menu(self, delegate) -> NSMenu:
        menu = NSMenu.alloc().init()
        self._status_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("", None, "")
        self._status_item.setEnabled_(False)
        menu.addItem_(self._status_item)
        menu.addItem_(NSMenuItem.separatorItem())
        for title, sel in (("Display Manager & Settings…", "openUI:"),
                           ("Bring pointer here", "goHome:"),
                           ("Restart", "restart:")):
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, sel, "")
            item.setTarget_(delegate)
            menu.addItem_(item)
        return menu

    def _update(self) -> None:
        state, tip = self.status()
        if self._status_item is not None:
            self._status_item.setTitle_(tip.split("\n")[0])
        # a file copy in progress shows its percentage on the Dock icon
        extra = tip.split("\n")[1] if "\n" in tip else ""
        badge = extra.rsplit(" ", 1)[-1] if extra.startswith("Receiving") else ""
        if badge != getattr(self, "_badge", ""):
            self._badge = badge
            self._app.dockTile().setBadgeLabel_(badge or None)
        if state != self._state and state in self._images:
            self._app.setApplicationIconImage_(self._images[state])
            self._state = state

    def run(self, done: threading.Event) -> None:
        from .. import icons
        try:
            info = NSBundle.mainBundle().infoDictionary()
            info["CFBundleName"] = "OpenShareMouse"
        except Exception:
            pass
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
        self._app = app
        for state in icons.STATES:
            path = icons.icon_file(self.icon_dir, state, "png")
            img = NSImage.alloc().initWithContentsOfFile_(str(path))
            if img is not None:
                self._images[state] = img
        delegate = _Delegate.alloc().init()
        delegate.shell = self
        delegate.done = done
        delegate.menu = self._make_menu(delegate)
        app.setDelegate_(delegate)
        self._delegate = delegate  # keep alive
        self._update()
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.5, delegate, "tick:", None, True)
        # The timer runs Python on the main thread every 0.5 s, which also lets
        # Ctrl+C / SIGTERM handlers run; they set `done`, and tick_ stops the loop.
        while not done.is_set():
            app.run()
