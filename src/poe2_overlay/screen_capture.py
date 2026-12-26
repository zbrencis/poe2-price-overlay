"""Fast screen capture and Path of Exile 2 foreground window helpers."""

from __future__ import annotations

import ctypes
import sys
from typing import Optional

import numpy as np


def get_primary_screen_size() -> tuple[int, int]:
    """Return (width, height) of the primary monitor."""
    try:
        import mss

        with mss.mss() as sct:
            mon = sct.monitors[1]
            return int(mon["width"]), int(mon["height"])
    except Exception:
        return (1920, 1080)


def capture_screen_bgr(monitor_index: int = 1) -> tuple[np.ndarray, int, int]:
    """Capture the screen into a BGR numpy array plus (offset_x, offset_y)."""
    import mss

    with mss.mss() as sct:
        mon = sct.monitors[monitor_index]
        raw = sct.grab(mon)
        bgra = np.array(raw, dtype=np.uint8)
        bgr = bgra[:, :, :3].copy()
        return bgr, int(mon["left"]), int(mon["top"])


def capture_region_bgr(x: int, y: int, width: int, height: int) -> np.ndarray:
    """Capture a small rectangular screen region into a BGR numpy array (fast ~2ms ROI grab)."""
    import mss

    region = {
        "left": int(x),
        "top": int(y),
        "width": max(1, int(width)),
        "height": max(1, int(height)),
    }
    with mss.mss() as sct:
        raw = sct.grab(region)
        bgra = np.array(raw, dtype=np.uint8)
        return bgra[:, :, :3].copy()


def get_cursor_pos() -> tuple[int, int]:
    """Return current global mouse cursor position (x, y)."""
    if sys.platform == "win32":
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        pt = POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    try:
        from pynput.mouse import Controller

        x, y = Controller().position
        return int(x), int(y)
    except Exception:
        return (960, 540)


def is_poe2_foreground() -> bool:
    """Return True if Path of Exile 2 is currently the active foreground window on Windows."""
    if sys.platform != "win32":
        return True
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.lower()
        return "path of exile 2" in title or "path of exile" in title
    except Exception:
        return True
