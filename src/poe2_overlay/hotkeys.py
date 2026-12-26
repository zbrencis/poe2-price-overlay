"""Global hotkey listener and single-action Ctrl+C clipboard reader for PoE 2."""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)


def _normalize_key_name(key) -> str:
    """Convert a pynput key object into a lowercase string like 'f7', 'escape', 'd'."""
    name = getattr(key, "name", None)
    if name:
        return str(name).lower()
    char = getattr(key, "char", None)
    if char:
        return str(char).lower()
    return str(key).lower().replace("'", "")


class GlobalHotkeyManager:
    """Listens for global scan, hover-price-check, and clear hotkeys via pynput."""

    def __init__(
        self,
        scan_key: str,
        hover_key: str,
        clear_key: str,
        hold_to_show: bool,
        on_scan_press: Callable[[], None],
        on_scan_release: Callable[[], None],
        on_hover_press: Callable[[], None],
        on_clear_press: Callable[[], None],
    ) -> None:
        self.scan_key = scan_key.lower()
        self.hover_key = hover_key.lower()
        self.clear_key = clear_key.lower()
        self.hold_to_show = hold_to_show
        self.on_scan_press = on_scan_press
        self.on_scan_release = on_scan_release
        self.on_hover_press = on_hover_press
        self.on_clear_press = on_clear_press
        self._listener = None
        self._scan_down = False

    def update_keys(self, scan_key: str, hover_key: str, clear_key: str, hold_to_show: bool) -> None:
        self.scan_key = scan_key.lower()
        self.hover_key = hover_key.lower()
        self.clear_key = clear_key.lower()
        self.hold_to_show = hold_to_show

    def start(self) -> None:
        from pynput import keyboard

        def _on_press(key):
            k = _normalize_key_name(key)
            if k == self.scan_key:
                if not self._scan_down:
                    self._scan_down = True
                    try:
                        self.on_scan_press()
                    except Exception as exc:
                        logger.exception("on_scan_press failed: %s", exc)
            elif k == self.hover_key:
                try:
                    self.on_hover_press()
                except Exception as exc:
                    logger.exception("on_hover_press failed: %s", exc)
            elif k == self.clear_key:
                try:
                    self.on_clear_press()
                except Exception as exc:
                    logger.exception("on_clear_press failed: %s", exc)

        def _on_release(key):
            k = _normalize_key_name(key)
            if k == self.scan_key:
                self._scan_down = False
                if self.hold_to_show:
                    try:
                        self.on_scan_release()
                    except Exception as exc:
                        logger.exception("on_scan_release failed: %s", exc)

        self._listener = keyboard.Listener(on_press=_on_press, on_release=_on_release)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None


def trigger_copy_and_read_clipboard(wait_ms: int = 130) -> Optional[str]:
    """Send a single Ctrl+C to copy the hovered PoE 2 item and return the clipboard text.

    Preserves and restores previous non-PoE clipboard text if nothing was copied.
    """
    import pyperclip
    from pynput.keyboard import Controller, Key

    sentinel = "__POE2_OVERLAY_SENTINEL__"
    try:
        previous = pyperclip.paste()
    except Exception:
        previous = ""

    try:
        pyperclip.copy(sentinel)
    except Exception:
        pass

    kb = Controller()
    with kb.pressed(Key.ctrl):
        kb.press("c")
        kb.release("c")

    deadline = time.monotonic() + max(0.08, wait_ms / 1000.0)
    copied = ""
    while time.monotonic() < deadline:
        time.sleep(0.025)
        try:
            cur = pyperclip.paste()
        except Exception:
            cur = ""
        if cur and cur != sentinel:
            copied = cur
            break

    if not copied:
        # Restore previous clipboard if nothing was hovered
        try:
            if previous and previous != sentinel:
                pyperclip.copy(previous)
        except Exception:
            pass
        return None

    return copied
