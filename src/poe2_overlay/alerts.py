"""Audio & visual jackpot alerts for high-value (>= 1 Divine) items."""

from __future__ import annotations

import io
import math
import struct
import sys
import threading
import wave
from functools import lru_cache

from .models import DetectedItem


def find_divine_jackpots(
    detections: list[DetectedItem],
    threshold_divine: float = 1.0,
) -> list[DetectedItem]:
    """Return detections meeting or exceeding the Divine alert threshold, sorted highest first."""
    hits = [d for d in detections if d.total_divine >= threshold_divine]
    hits.sort(key=lambda d: d.total_divine, reverse=True)
    return hits


@lru_cache(maxsize=4)
def _build_soft_chime_wav(volume: float = 0.16, sample_rate: int = 22050) -> bytes:
    """Synthesize a gentle, warm two-note glass/bell chime as an in-memory 16-bit PCM WAV.

    Avoids the harsh full-volume square wave of winsound.Beep() by using smooth sine waves
    with a soft attack and natural exponential decay at low volume (~16%).
    """
    vol = max(0.02, min(0.5, float(volume)))
    notes = [
        # (start_sec, duration_sec, freq_hz, weight)
        (0.00, 0.34, 523.25, 0.85),  # C5 — soft warm base
        (0.00, 0.24, 1046.5, 0.18),  # C6 subtle harmonic
        (0.11, 0.42, 659.25, 0.90),  # E5 — gentle ascending fifth-feel
        (0.11, 0.30, 1318.5, 0.15),  # E6 subtle shimmer
    ]
    total_sec = 0.56
    n_samples = int(sample_rate * total_sec)
    mix = [0.0] * n_samples

    for start_s, dur_s, freq, weight in notes:
        i0 = int(start_s * sample_rate)
        n_note = int(dur_s * sample_rate)
        attack_n = max(1, int(0.018 * sample_rate))  # 18ms smooth fade-in (no click/pop)
        omega = 2.0 * math.pi * freq / sample_rate
        decay_k = 6.5 / max(0.05, dur_s)
        for j in range(n_note):
            idx = i0 + j
            if idx >= n_samples:
                break
            t = j / sample_rate
            env = (j / attack_n) if j < attack_n else math.exp(-decay_k * (t - 0.018))
            mix[idx] += math.sin(omega * j) * env * weight

    peak = max((abs(v) for v in mix), default=1.0) or 1.0
    scale = (32767.0 * vol) / peak
    pcm = struct.pack(f"<{n_samples}h", *(max(-32767, min(32767, int(v * scale))) for v in mix))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def play_divine_chime(volume: float = 0.16) -> None:
    """Play a soft, pleasant, non-blocking chime on Windows (respects Windows volume mixer)."""
    if sys.platform != "win32":
        return

    wav_bytes = _build_soft_chime_wav(volume=volume)

    def _run() -> None:
        try:
            import winsound

            winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()
