"""Fast screen capture and Path of Exile 2 foreground window helpers."""

from __future__ import annotations

import ctypes
import sys
from typing import Optional

import numpy as np


def get_poe2_window_rect() -> Optional[tuple[int, int, int, int]]:
    """Return (left, top, right, bottom) of the active or visible Path of Exile 2 window on Windows."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        def _title_of(hwnd: int) -> str:
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            return buf.value.lower()

        hwnd = user32.GetForegroundWindow()
        if hwnd and ("path of exile 2" in _title_of(hwnd) or "path of exile" in _title_of(hwnd)):
            rc = RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rc)) and (rc.right - rc.left) > 200:
                return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    except Exception:
        pass
    return None


def get_active_monitor_index() -> int:
    """Return 1-based mss monitor index containing the PoE 2 window (defaults to primary monitor 1)."""
    try:
        import mss

        rect = get_poe2_window_rect()
        if rect is None:
            return 1
        cx = (rect[0] + rect[2]) // 2
        cy = (rect[1] + rect[3]) // 2
        with mss.mss() as sct:
            for idx in range(1, len(sct.monitors)):
                mon = sct.monitors[idx]
                if (
                    mon["left"] <= cx < mon["left"] + mon["width"]
                    and mon["top"] <= cy < mon["top"] + mon["height"]
                ):
                    return idx
    except Exception:
        pass
    return 1


def get_active_monitor_bounds() -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the monitor containing PoE 2 without grabbing pixels."""
    try:
        import mss

        idx = get_active_monitor_index()
        with mss.mss() as sct:
            if idx < 1 or idx >= len(sct.monitors):
                idx = 1
            mon = sct.monitors[idx]
            return int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])
    except Exception:
        return (0, 0, 1920, 1080)


def get_primary_screen_size() -> tuple[int, int]:
    """Return (width, height) of the primary monitor."""
    try:
        import mss

        with mss.mss() as sct:
            mon = sct.monitors[1]
            return int(mon["width"]), int(mon["height"])
    except Exception:
        return (1920, 1080)


def capture_screen_bgr(monitor_index: Optional[int] = None) -> tuple[np.ndarray, int, int]:
    """Capture the target monitor (auto-detecting PoE 2's monitor when None) into BGR + (offset_x, offset_y)."""
    import mss

    idx = get_active_monitor_index() if monitor_index is None else int(monitor_index)
    with mss.mss() as sct:
        if idx < 1 or idx >= len(sct.monitors):
            idx = 1
        mon = sct.monitors[idx]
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
