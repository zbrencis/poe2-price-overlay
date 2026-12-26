"""Audio & visual jackpot alerts for high-value (>= 1 Divine) items."""

from __future__ import annotations

import sys
import threading

from .models import DetectedItem


def find_divine_jackpots(
    detections: list[DetectedItem],
    threshold_divine: float = 1.0,
) -> list[DetectedItem]:
    """Return detections meeting or exceeding the Divine alert threshold, sorted highest first."""
    hits = [d for d in detections if d.total_divine >= threshold_divine]
    hits.sort(key=lambda d: d.total_divine, reverse=True)
    return hits


def play_divine_chime() -> None:
    """Play a pleasant, non-blocking high-value chime on Windows (no external assets needed)."""
    if sys.platform != "win32":
        return

    def _run() -> None:
        try:
            import winsound

            # Ascending golden triad (PoE Divine-drop inspired chime)
            winsound.Beep(784, 95)   # G5
            winsound.Beep(988, 95)   # B5
            winsound.Beep(1319, 180) # E6
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()
