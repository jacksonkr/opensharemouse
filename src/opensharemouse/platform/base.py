"""The interface each operating-system backend implements."""

from __future__ import annotations

from typing import Optional, Protocol, Sequence

from ..geometry import Rect

# Every event we inject carries this marker so our own hooks can ignore it.
INJECT_MAGIC = 0x05AE_0C5E

BUTTONS = ("left", "right", "middle", "x1", "x2")


class InputHandler(Protocol):
    """Implemented by the Node. Called on the backend's hook thread.

    Each method must return quickly; the return value says whether the event
    should be swallowed (True) or passed on to the local OS (False).
    """

    def on_mouse_move(self, x: float, y: float, dx: float, dy: float) -> bool: ...
    def on_mouse_button(self, button: str, down: bool) -> bool: ...
    def on_wheel(self, dx: float, dy: float) -> bool: ...
    def on_key(self, name: Optional[str], down: bool) -> bool: ...


class Backend:
    os_name = "unknown"
    # can input we inject reach this computer's lock screen (to type the password)?
    injects_when_locked = False

    # -- lifecycle ---------------------------------------------------------
    def start(self, handler: InputHandler) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    # -- geometry ----------------------------------------------------------
    def screens(self) -> Sequence[Rect]:
        """Monitor rectangles, primary first."""
        raise NotImplementedError

    def cursor_pos(self) -> tuple[float, float]:
        raise NotImplementedError

    # -- capture (pointer is on another machine) ---------------------------
    def begin_capture(self) -> None:
        """Freeze the local pointer; from now on report on_mouse_move with
        relative dx/dy.  Called on the hook thread, must be fast."""
        raise NotImplementedError

    def end_capture(self, x: float, y: float) -> None:
        """Release the pointer and put it at (x, y)."""
        raise NotImplementedError

    def warp_cursor(self, x: float, y: float) -> None:
        """Move the local pointer to (x, y) (jumping a gap / wrapping around).
        Called on the hook thread while not capturing."""
        raise NotImplementedError

    def show_locator(self, spot, arrows, follow) -> None:
        """Briefly (1 s) highlight the pointer.  spot: (x, y) to spotlight on
        this computer, or None.  arrows: [(monitor Rect, (x, y) to point at)].
        follow: None, or a function returning the pointer's current (x, y)."""

    def set_cursor_hidden(self, hidden: bool) -> None:
        """Cosmetic: hide/show the local pointer. Called off the hook thread."""

    # -- dragging files to another computer ------------------------------------
    def drag_files(self, x: float, y: float) -> Optional[list]:
        """The left button is held and the pointer pushes against an edge at
        (x, y): if files are being dragged, return their paths.  Called
        repeatedly while pushing; may need a few calls before it knows."""
        return None

    def cancel_drag(self, origin: Optional[tuple]) -> None:
        """The dragged files went to another computer: cancel the drag here
        and let go of the left button (back at `origin`, if given, where a
        drop does nothing).  May block for a moment."""

    def start_drag(self, paths: Sequence[str], x: float, y: float, done=None,
                   native: bool = False) -> None:
        """Files dragged in from another computer: press the left button at
        (x, y) and start a real drag of `paths`.  Letting go drops them; then
        done("copy" | "move" | "link" | None) is called (any thread); before
        that done("started") once the drag is under way, or done("failed").  Copy
        is the default; the OS's usual keys choose move or link.  native: the
        files are this computer's own, so the OS's own defaults apply."""

    def trash(self, paths: Sequence[str]) -> bool:
        """Put files in the Recycle Bin / Trash (they were moved elsewhere)."""
        return False

    def user_active(self) -> None:
        """Count as user activity: wake the display, reset the idle timers."""

    def keep_awake(self, on: bool) -> None:
        """Prevent (or allow again) idle system sleep. The display may still sleep.
        Always called from the same thread."""

    def screen_locked(self) -> bool:
        """Is this computer showing its lock / login screen?  (Polled each second.)"""
        return False

    def health_check(self) -> None:
        """Called every second; repair hooks the OS may have dropped."""

    # -- injection ---------------------------------------------------------
    def inject_move(self, x: float, y: float, dx: float, dy: float) -> None:
        raise NotImplementedError

    def inject_button(self, button: str, down: bool) -> None:
        raise NotImplementedError

    def inject_wheel(self, dx: float, dy: float) -> None:
        """dx/dy in Windows wheel units (120 = one notch), positive = up/right."""
        raise NotImplementedError

    def inject_key(self, name: str, down: bool) -> None:
        raise NotImplementedError

    # -- clipboard (always called from one dedicated thread) ---------------
    def clipboard_seq(self) -> int:
        raise NotImplementedError

    def get_clipboard_text(self) -> Optional[str]:
        raise NotImplementedError

    def set_clipboard_text(self, text: str) -> None:
        raise NotImplementedError

    def get_clipboard_formats(self) -> dict:
        """Richer clipboard contents besides plain text: any of
        {"html": str, "rtf": str, "png": bytes}."""
        return {}

    def set_clipboard_formats(self, formats: dict) -> None:
        """Replace the clipboard with "text" plus any of html / rtf / png."""
        self.set_clipboard_text(formats.get("text") or "")

    def get_clipboard_files(self) -> Optional[list]:
        """Paths of files/folders copied in Explorer or Finder, or None."""
        return None

    def set_clipboard_files(self, paths: Sequence[str]) -> None:
        """Put files on the clipboard so that Paste in Explorer/Finder copies them."""
