"""Grid alignment refinement, open-panel detection, and cell occupancy for PoE 2 UI panels."""

from __future__ import annotations

import cv2
import numpy as np

from .models import ScanZone


def refine_zone_grid(screen_bgr: np.ndarray, zone: ScanZone, search_pad: int = 24) -> ScanZone:
    """Snap a loosely calibrated ScanZone onto exact PoE 2 grid cell borders."""
    H, W = screen_bgr.shape[:2]
    pad = min(search_pad, max(8, int(zone.cell_width * 0.45)))
    x0 = max(0, zone.x - pad)
    y0 = max(0, zone.y - pad)
    x1 = min(W, zone.x + zone.width + pad)
    y1 = min(H, zone.y + zone.height + pad)
    if (x1 - x0) < zone.cols * 10 or (y1 - y0) < zone.rows * 10:
        return zone

    gray = cv2.cvtColor(screen_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)).mean(axis=0)
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)).mean(axis=1)

    est_cw = zone.width / max(1, zone.cols)
    est_ch = zone.height / max(1, zone.rows)

    best_x = _find_best_grid_axis(gx, zone.cols, est_cw, zone.x - x0)
    best_y = _find_best_grid_axis(gy, zone.rows, est_ch, zone.y - y0)

    if best_x is None or best_y is None:
        return zone

    rx = int(round(x0 + best_x[0]))
    rw = int(round(best_x[1] * zone.cols))
    ry = int(round(y0 + best_y[0]))
    rh = int(round(best_y[1] * zone.rows))

    if abs(rx - zone.x) > pad or abs(ry - zone.y) > pad:
        return zone
    if abs(rw - zone.width) > zone.width * 0.08 or abs(rh - zone.height) > zone.height * 0.08:
        return zone

    return ScanZone(
        name=zone.name,
        x=rx,
        y=ry,
        width=rw,
        height=rh,
        cols=zone.cols,
        rows=zone.rows,
        enabled=zone.enabled,
        zone_type=zone.zone_type,
    )


def is_panel_open(screen_bgr: np.ndarray, zone: ScanZone) -> bool:
    """Heuristically verify that a PoE 2 grid UI panel is actually open inside `zone`.

    Prevents wasting time or producing false positives when Ritual Favours,
    Inventory, or Stash is closed and gameplay/fire/terrain is visible behind it.
    Checks two strong PoE 2 UI invariants:
      1. Periodic Sobel edge peaks aligned to the grid's (cols, rows) cell borders.
      2. Predominantly dark UI tile background (PoE 2 grids are near-black obsidian).
    """
    H, W = screen_bgr.shape[:2]
    x0 = max(0, zone.x)
    y0 = max(0, zone.y)
    x1 = min(W, zone.x + zone.width)
    y1 = min(H, zone.y + zone.height)
    if (x1 - x0) < zone.cols * 10 or (y1 - y0) < zone.rows * 10:
        return False

    roi = screen_bgr[y0:y1, x0:x1]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float32)

    # Check 1: Dark UI interior (even a mostly-full inventory has dark cell borders/gaps)
    p30 = float(np.percentile(gray, 30))
    p60 = float(np.percentile(gray, 60))
    if p30 > 46.0 or p60 > 85.0:
        return False

    # Check 2: Grid periodicity along X and Y (Sobel peak at grid lines vs interior median)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)).mean(axis=0)
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)).mean(axis=1)

    cw = (x1 - x0) / max(1, zone.cols)
    ch = (y1 - y0) / max(1, zone.rows)

    def _axis_ratio(prof: np.ndarray, count: int, step: float) -> float:
        n = len(prof)
        win = 1 if step < 36.0 else 2
        line_vals = []
        for k in range(1, count):
            idx = int(round(k * step))
            lo = max(0, idx - win)
            hi = min(n, idx + win + 1)
            if hi > lo:
                line_vals.append(float(prof[lo:hi].max()))
        if not line_vals:
            return 0.0
        med_bg = max(1.0, float(np.median(prof)))
        return float(np.percentile(line_vals, 35)) / med_bg

    rx = _axis_ratio(gx, zone.cols, cw)
    ry = _axis_ratio(gy, zone.rows, ch)

    # Open PoE 2 grids have crisp regular grid borders on BOTH axes
    return rx >= 1.32 and ry >= 1.32


def compute_zone_signature(screen_bgr: np.ndarray, zone: ScanZone) -> np.ndarray | None:
    """Compute a compact 32x32 grayscale perceptual signature for fast change detection (Ritual rerolls)."""
    H, W = screen_bgr.shape[:2]
    x0, y0 = max(0, zone.x), max(0, zone.y)
    x1, y1 = min(W, zone.x + zone.width), min(H, zone.y + zone.height)
    if (x1 - x0) < 32 or (y1 - y0) < 32:
        return None
    gray = cv2.cvtColor(screen_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)


def _find_best_grid_axis(
    profile: np.ndarray,
    count: int,
    est_step: float,
    est_start: float,
) -> tuple[float, float] | None:
    n = len(profile)
    step_min = max(10.0, est_step * 0.94)
    step_max = est_step * 1.06
    pad = min(18, max(6, int(est_step * 0.35)))
    start_min = max(0, int(est_start - pad))
    start_max = min(n - 1, int(est_start + pad))

    best_score = -1.0
    best_pair: tuple[float, float] | None = None

    for step in np.linspace(step_min, step_max, 45):
        span = step * count
        for start in range(start_min, start_max + 1):
            if int(round(start + span)) >= n:
                continue
            idxs = np.rint(start + np.arange(count + 1) * step).astype(int)
            score = float(profile[idxs].sum())
            if score > best_score:
                best_score = score
                best_pair = (float(start), float(step))
    return best_pair


def detect_occupied_cells(screen_bgr: np.ndarray, zone: ScanZone) -> np.ndarray:
    """Return boolean matrix (rows x cols) indicating which grid slots contain an item."""
    H, W = screen_bgr.shape[:2]
    occupied = np.zeros((zone.rows, zone.cols), dtype=bool)
    cw = zone.cell_width
    ch = zone.cell_height

    cell_stds = np.zeros((zone.rows, zone.cols), dtype=np.float32)
    cell_maxv = np.zeros((zone.rows, zone.cols), dtype=np.float32)
    cell_blue_tint = np.zeros((zone.rows, zone.cols), dtype=np.float32)
    cell_mean_v = np.zeros((zone.rows, zone.cols), dtype=np.float32)

    pad_x = max(2, int(cw * 0.10))
    pad_y = max(2, int(ch * 0.10))

    for r in range(zone.rows):
        for c in range(zone.cols):
            x0 = max(0, int(round(zone.x + c * cw)) + pad_x)
            y0 = max(0, int(round(zone.y + r * ch)) + pad_y)
            x1 = min(W, int(round(zone.x + (c + 1) * cw)) - pad_x)
            y1 = min(H, int(round(zone.y + (r + 1) * ch)) - pad_y)
            if x1 <= x0 or y1 <= y0:
                continue
            patch = screen_bgr[y0:y1, x0:x1]
            b = patch[:, :, 0].astype(np.float32)
            g = patch[:, :, 1].astype(np.float32)
            red = patch[:, :, 2].astype(np.float32)
            v = np.maximum(np.maximum(b, g), red)
            cell_stds[r, c] = float(v.std())
            cell_maxv[r, c] = float(np.percentile(v, 95))
            cell_mean_v[r, c] = float(v.mean())
            cell_blue_tint[r, c] = float((b - red).mean())

    empty_std = min(8.0, float(np.percentile(cell_stds, 25)))
    empty_mean = min(18.0, float(np.percentile(cell_mean_v, 25)))

    for r in range(zone.rows):
        for c in range(zone.cols):
            is_blue_backdrop = cell_blue_tint[r, c] > 5.0 and cell_mean_v[r, c] > empty_mean + 3.0
            is_bright_art = cell_stds[r, c] > max(10.5, empty_std + 6.0) and cell_maxv[r, c] > 42.0
            is_dim_art = cell_stds[r, c] > max(7.5, empty_std + 4.5) and cell_mean_v[r, c] > empty_mean + 5.0
            if is_blue_backdrop or is_bright_art or is_dim_art:
                occupied[r, c] = True

    return occupied
