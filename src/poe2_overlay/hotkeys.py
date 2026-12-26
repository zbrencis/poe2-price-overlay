"""Global hotkey listener and hardware-scancode Ctrl+C clipboard reader for PoE 2."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SENTINEL_TEXT = "__POE2_OVERLAY_SENTINEL__"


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
        self._hover_down = False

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
                if not self._hover_down:
                    self._hover_down = True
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
            elif k == self.hover_key:
                self._hover_down = False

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


def _send_win32_ctrl_c() -> None:
    """Send Ctrl+C on Windows with real hardware scan codes and per-frame delays.

    DirectX/Vulkan games like Path of Exile 2 ignore KEYEVENTF_UNICODE events
    and can miss zero-delay presses; using hardware scan codes + ~25ms hold
    ensures PoE 2 reliably copies the hovered item.
    """
    user32 = ctypes.windll.user32
    VK_LCONTROL = 0xA2
    VK_C = 0x43
    KEYEVENTF_KEYUP = 0x0002

    scan_ctrl = user32.MapVirtualKeyW(VK_LCONTROL, 0) & 0xFF
    scan_c = user32.MapVirtualKeyW(VK_C, 0) & 0xFF

    # Release any stray Shift/Alt modifiers briefly isn't needed, just cleanly press LCtrl + C
    user32.keybd_event(VK_LCONTROL, scan_ctrl, 0, 0)
    time.sleep(0.028)
    user32.keybd_event(VK_C, scan_c, 0, 0)
    time.sleep(0.032)
    user32.keybd_event(VK_C, scan_c, KEYEVENTF_KEYUP, 0)
    time.sleep(0.022)
    user32.keybd_event(VK_LCONTROL, scan_ctrl, KEYEVENTF_KEYUP, 0)


def _send_ctrl_c() -> None:
    if sys.platform == "win32":
        _send_win32_ctrl_c()
        return
    from pynput.keyboard import Controller, Key

    kb = Controller()
    with kb.pressed(Key.ctrl):
        time.sleep(0.025)
        kb.press("c")
        time.sleep(0.030)
        kb.release("c")
        time.sleep(0.020)


def trigger_copy_and_read_clipboard(wait_ms: int = 380) -> Optional[str]:
    """Send hardware-scancode Ctrl+C to copy the hovered PoE 2 item and return clipboard text.

    Preserves and restores previous non-PoE clipboard text if nothing new was copied.
    """
    import pyperclip

    try:
        previous = pyperclip.paste()
    except Exception:
        previous = ""

    try:
        pyperclip.copy(SENTINEL_TEXT)
    except Exception:
        pass

    # Small yield so the trigger key (e.g. F8) finishes settling before Ctrl+C arrives
    time.sleep(0.025)
    _send_ctrl_c()

    deadline = time.monotonic() + max(0.18, wait_ms / 1000.0)
    copied = ""
    while time.monotonic() < deadline:
        time.sleep(0.025)
        try:
            cur = pyperclip.paste()
        except Exception:
            cur = ""
        if cur and cur != SENTINEL_TEXT:
            copied = cur
            break

    if not copied:
        # Restore previous clipboard if nothing was copied
        try:
            if previous and previous != SENTINEL_TEXT:
                pyperclip.copy(previous)
        except Exception:
            pass
        return None

    return copied
