"""Global hotkey listener and hardware-scancode Ctrl+C clipboard reader for PoE 2."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SENTINEL_TEXT = "__POE2_OVERLAY_SENTINEL__"


_MOD_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "ctrl_l": "ctrl",
    "ctrl_r": "ctrl",
    "alt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "alt_gr": "alt",
    "shift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
}

_KEY_ALIASES: dict[str, str] = {
    "esc": "escape",
    "del": "delete",
    "ret": "enter",
    "return": "enter",
}


def parse_hotkey_spec(spec: str) -> tuple[frozenset[str], str]:
    """Parse hotkey spec like 'ctrl+c', 'alt+d', 'f8', or 'control + d' into (modifiers, main_key)."""
    raw = (spec or "").strip().lower()
    if not raw:
        return (frozenset(), "")
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    mods: set[str] = set()
    main = ""
    for p in parts:
        if p in _MOD_ALIASES:
            mods.add(_MOD_ALIASES[p])
        else:
            main = _KEY_ALIASES.get(p, p)
    return (frozenset(mods), main)


def is_native_ctrl_c(spec: str) -> bool:
    """True when the configured hover hotkey is Ctrl+C (handled natively by PoE 2 + clipboard watcher)."""
    mods, main = parse_hotkey_spec(spec)
    return mods == frozenset({"ctrl"}) and main == "c"


def _normalize_key_name(key) -> str:
    """Convert a pynput key object into a lowercase string like 'f7', 'escape', 'c', 'ctrl'."""
    name = getattr(key, "name", None)
    if name:
        low = str(name).lower()
        return _MOD_ALIASES.get(low, _KEY_ALIASES.get(low, low))
    char = getattr(key, "char", None)
    if char:
        # On Windows, Ctrl+A..Ctrl+Z produce ASCII control chars \x01..\x1a
        if len(char) == 1 and 1 <= ord(char) <= 26:
            return chr(ord("a") + ord(char) - 1)
        return str(char).lower()
    vk = getattr(key, "vk", None)
    if isinstance(vk, int):
        if 65 <= vk <= 90:
            return chr(vk + 32)
        if 48 <= vk <= 57:
            return chr(vk)
    return str(key).lower().replace("'", "")


class GlobalHotkeyManager:
    """Listens for global scan, hover-price-check (single key or modifier combo), and clear hotkeys via pynput."""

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
        filter_key: str = "",
        on_filter_press: Optional[Callable[[], None]] = None,
    ) -> None:
        self.scan_key = scan_key.lower()
        self.hover_key = hover_key.lower()
        self.clear_key = clear_key.lower()
        self.filter_key = filter_key.lower()
        self.hold_to_show = hold_to_show
        self.on_scan_press = on_scan_press
        self.on_scan_release = on_scan_release
        self.on_hover_press = on_hover_press
        self.on_clear_press = on_clear_press
        self.on_filter_press = on_filter_press
        self._listener = None
        self._scan_down = False
        self._hover_down = False
        self._filter_down = False
        self._pressed_mods: set[str] = set()
        self._scan_spec = parse_hotkey_spec(self.scan_key)
        self._hover_spec = parse_hotkey_spec(self.hover_key)
        self._clear_spec = parse_hotkey_spec(self.clear_key)
        self._filter_spec = parse_hotkey_spec(self.filter_key)

    def update_keys(
        self,
        scan_key: str,
        hover_key: str,
        clear_key: str,
        hold_to_show: bool,
        filter_key: str = "",
    ) -> None:
        self.scan_key = scan_key.lower()
        self.hover_key = hover_key.lower()
        self.clear_key = clear_key.lower()
        self.filter_key = filter_key.lower()
        self.hold_to_show = hold_to_show
        self._scan_spec = parse_hotkey_spec(self.scan_key)
        self._hover_spec = parse_hotkey_spec(self.hover_key)
        self._clear_spec = parse_hotkey_spec(self.clear_key)
        self._filter_spec = parse_hotkey_spec(self.filter_key)

    def _matches(self, k: str, spec: tuple[frozenset[str], str]) -> bool:
        req_mods, main = spec
        if not main or k != main:
            return False
        if req_mods:
            return req_mods.issubset(self._pressed_mods)
        return not self._pressed_mods

    def start(self) -> None:
        from pynput import keyboard

        def _on_press(key):
            k = _normalize_key_name(key)
            if k in {"ctrl", "alt", "shift"}:
                self._pressed_mods.add(k)
                return

            if self._matches(k, self._scan_spec):
                if not self._scan_down:
                    self._scan_down = True
                    try:
                        self.on_scan_press()
                    except Exception as exc:
                        logger.exception("on_scan_press failed: %s", exc)
            elif self.on_filter_press is not None and self._matches(k, self._filter_spec):
                if not self._filter_down:
                    self._filter_down = True
                    try:
                        self.on_filter_press()
                    except Exception as exc:
                        logger.exception("on_filter_press failed: %s", exc)
            elif not is_native_ctrl_c(self.hover_key) and self._matches(k, self._hover_spec):
                if not self._hover_down:
                    self._hover_down = True
                    try:
                        self.on_hover_press()
                    except Exception as exc:
                        logger.exception("on_hover_press failed: %s", exc)
            elif self._matches(k, self._clear_spec):
                try:
                    self.on_clear_press()
                except Exception as exc:
                    logger.exception("on_clear_press failed: %s", exc)

        def _on_release(key):
            k = _normalize_key_name(key)
            if k in {"ctrl", "alt", "shift"}:
                self._pressed_mods.discard(k)
                return
            if k == self._scan_spec[1]:
                self._scan_down = False
                if self.hold_to_show:
                    try:
                        self.on_scan_release()
                    except Exception as exc:
                        logger.exception("on_scan_release failed: %s", exc)
            elif k == self._filter_spec[1]:
                self._filter_down = False
            elif k == self._hover_spec[1]:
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
    VK_LMENU = 0xA4
    VK_RMENU = 0xA5
    VK_LSHIFT = 0xA0
    VK_RSHIFT = 0xA1
    KEYEVENTF_KEYUP = 0x0002

    # If the user triggered a combo like alt+d or shift+d, release Alt/Shift briefly
    # so PoE 2 sees a clean Ctrl+C.
    for mod_vk in (VK_LMENU, VK_RMENU, VK_LSHIFT, VK_RSHIFT):
        if user32.GetAsyncKeyState(mod_vk) & 0x8000:
            sc = user32.MapVirtualKeyW(mod_vk, 0) & 0xFF
            user32.keybd_event(mod_vk, sc, KEYEVENTF_KEYUP, 0)

    scan_ctrl = user32.MapVirtualKeyW(VK_LCONTROL, 0) & 0xFF
    scan_c = user32.MapVirtualKeyW(VK_C, 0) & 0xFF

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
