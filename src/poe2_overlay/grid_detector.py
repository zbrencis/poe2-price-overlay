"""Grid alignment refinement, open-panel detection, and cell occupancy for PoE 2 UI panels."""

from __future__ import annotations

import cv2
import numpy as np

from .models import ScanZone


def refine_zone_grid(screen_bgr: np.ndarray, zone: ScanZone, search_pad: int | None = None) -> ScanZone:
    """Snap a loosely calibrated ScanZone onto exact PoE 2 grid cell borders (resolution-independent)."""
    H, W = screen_bgr.shape[:2]
    est_cw = zone.width / max(1, zone.cols)
    est_ch = zone.height / max(1, zone.rows)
    auto_pad = max(20, int(round(max(est_cw, est_ch) * 0.65)))
    pad = auto_pad if search_pad is None else max(8, int(search_pad))
    x0 = max(0, zone.x - pad)
    y0 = max(0, zone.y - pad)
    x1 = min(W, zone.x + zone.width + pad)
    y1 = min(H, zone.y + zone.height + pad)
    if (x1 - x0) < zone.cols * 10 or (y1 - y0) < zone.rows * 10:
        return zone

    gray = cv2.cvtColor(screen_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)).mean(axis=0)
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)).mean(axis=1)

    best_x = _find_best_grid_axis(gx, zone.cols, est_cw, zone.x - x0, max_shift=pad)
    best_y = _find_best_grid_axis(gy, zone.rows, est_ch, zone.y - y0, max_shift=pad)

    if best_x is None or best_y is None:
        return zone

    rx = int(round(x0 + best_x[0]))
    rw = int(round(best_x[1] * zone.cols))
    ry = int(round(y0 + best_y[0]))
    rh = int(round(best_y[1] * zone.rows))

    if abs(rx - zone.x) > pad or abs(ry - zone.y) > pad:
        return zone
    if abs(rw - zone.width) > zone.width * 0.12 or abs(rh - zone.height) > zone.height * 0.12:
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


def _panel_open_metrics(screen_bgr: np.ndarray, zone: ScanZone) -> tuple[bool, float, float, float, float]:
    """Compute resolution-normalized grid-openness metrics: (is_open, rx, ry, p30, p60)."""
    H, W = screen_bgr.shape[:2]
    x0 = max(0, zone.x)
    y0 = max(0, zone.y)
    x1 = min(W, zone.x + zone.width)
    y1 = min(H, zone.y + zone.height)
    if (x1 - x0) < zone.cols * 10 or (y1 - y0) < zone.rows * 10:
        return (False, 0.0, 0.0, 255.0, 255.0)

    # Normalize ROI to canonical cell size so Sobel border ratios are identical on 1080p, 2K, and 4K
    cell_norm = 20 if max(zone.cols, zone.rows) >= 20 else 32
    norm_w = zone.cols * cell_norm
    norm_h = zone.rows * cell_norm
    roi = cv2.resize(screen_bgr[y0:y1, x0:x1], (norm_w, norm_h), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float32)

    # Check 1: Dark UI interior (even a full Ritual/Expedition grid has dark cell borders/gaps)
    p30 = float(np.percentile(gray, 30))
    p60 = float(np.percentile(gray, 60))
    if p30 > 54.0 or p60 > 102.0:
        return (False, 0.0, 0.0, p30, p60)

    # Check 1b: All 4 outer strips (col 0, last col, row 0, last row) must also be inside the dark panel
    # Prevents accepting a box shifted by 1-2 cells off the real grid onto bright gameplay/frames
    cn = cell_norm
    edge_strips = (
        gray[:, :cn],
        gray[:, -cn:],
        gray[:cn, :],
        gray[-cn:, :],
    )
    if any(float(np.percentile(strip, 35)) > 62.0 for strip in edge_strips):
        return (False, 0.0, 0.0, p30, p60)

    # Check 2: Grid periodicity AND line continuity along X and Y
    # Real PoE 2 grids have continuous straight borders from edge to edge (~0.95-1.00);
    # the Passive Skill Tree / Atlas / dark terrain only have scattered nodes/circles (< 0.60).
    gx2 = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy2 = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    gx = gx2.mean(axis=0)
    gy = gy2.mean(axis=1)

    step = float(cell_norm)

    def _axis_stats(prof: np.ndarray, edge2d: np.ndarray, count: int, vertical: bool) -> tuple[float, float]:
        n = len(prof)
        win = 2
        line_vals = []
        cont_vals = []
        for k in range(1, count):
            idx = int(round(k * step))
            lo = max(0, idx - win)
            hi = min(n, idx + win + 1)
            if hi > lo:
                line_vals.append(float(prof[lo:hi].max()))
                if vertical:
                    strip_max = edge2d[:, lo:hi].max(axis=1)
                else:
                    strip_max = edge2d[lo:hi, :].max(axis=0)
                cont_vals.append(float((strip_max > 10.0).mean()))
        if not line_vals:
            return (0.0, 0.0)
        med_bg = max(1.0, float(np.median(prof)))
        ratio = float(np.percentile(line_vals, 35)) / med_bg
        continuity = float(np.percentile(cont_vals, 25))
        return (ratio, continuity)

    rx, cx_cont = _axis_stats(gx, gx2, zone.cols, vertical=True)
    ry, cy_cont = _axis_stats(gy, gy2, zone.rows, vertical=False)

    is_open = rx >= 1.22 and ry >= 1.22 and cx_cont >= 0.72 and cy_cont >= 0.72
    return (is_open, rx, ry, p30, p60)


def is_panel_open(screen_bgr: np.ndarray, zone: ScanZone) -> bool:
    """Heuristically verify that a PoE 2 grid UI panel is actually open inside `zone`.

    Works identically across 1080p, 2K (1440p), 4K (2160p), and ultrawide by normalizing
    the ROI to a canonical per-cell resolution before evaluating Sobel grid periodicity.
    """
    ok, _, _, _, _ = _panel_open_metrics(screen_bgr, zone)
    return ok


def fast_roi_might_be_dark_panel(roi_bgr: np.ndarray) -> bool:
    """Ultra-fast (~0.1ms) pre-check before running Sobel/refinement in background polling.

    Samples 1/64 of pixels to reject bright gameplay/hideout terrain with ~0% CPU.
    """
    if roi_bgr.size == 0 or roi_bgr.shape[0] < 32 or roi_bgr.shape[1] < 32:
        return False
    sub = roi_bgr[::8, ::8]
    # Fast approximate luminance (B+G+R)/3 without full cvtColor
    lum = sub.mean(axis=2)
    p30 = float(np.percentile(lum, 30))
    p60 = float(np.percentile(lum, 60))
    return p30 <= 58.0 and p60 <= 108.0


def is_stash_open_in_screen(screen_bgr: np.ndarray) -> bool:
    """Return True if the PoE 2 Stash (12x12 or 24x24) is currently open on the far-left edge."""
    H, W = screen_bgr.shape[:2]
    ui_h = min(float(H), float(W) * (9.0 / 16.0))
    ui_w = ui_h * (16.0 / 9.0)
    x_off = (float(W) - ui_w) * 0.5
    y_off = (float(H) - ui_h) * 0.5

    sx = max(0, int(round(x_off + ui_w * 0.0095)))
    sy = max(0, int(round(y_off + ui_h * 0.1450)))
    sw = int(round(ui_w * 0.3290))
    sh = int(round(ui_h * 0.5850))
    if sx + sw > W or sy + sh > H:
        return False
    if not fast_roi_might_be_dark_panel(screen_bgr[sy : sy + sh, sx : sx + sw]):
        return False

    # Use tight search_pad so Stash check stays strictly on the far-left edge and never overlaps Ritual
    tight_pad = max(10, int(round(ui_h * 0.014)))
    for cols, rows, zt in ((12, 12, "stash"), (24, 24, "stash_quad")):
        z = ScanZone(name="Stash", x=sx, y=sy, width=sw, height=sh, cols=cols, rows=rows, enabled=True, zone_type=zt)
        rz = refine_zone_grid(screen_bgr, z, search_pad=tight_pad)
        if is_panel_open(screen_bgr, rz):
            return True
    return False


def locate_grid_zone(screen_bgr: np.ndarray, zone: ScanZone) -> tuple[ScanZone, bool]:
    """Locate and snap a PoE 2 grid panel inside its valid screen region.

    Fast path (~2ms): refines `zone` near its current coordinates and checks `is_panel_open`.
    Fallback (~40ms, used on manual F7): scans the valid region for `zone.zone_type` at normalized
    540p scale. Ritual and Expedition are strictly prevented from matching the far-left Stash panel.
    """
    refined = refine_zone_grid(screen_bgr, zone)
    if is_panel_open(screen_bgr, refined):
        return refined, True

    # Never fall back to wide search for Ritual/Expedition while Stash is open
    if zone.zone_type in ("ritual", "expedition") and is_stash_open_in_screen(screen_bgr):
        return refined, False

    H, W = screen_bgr.shape[:2]
    if H < 300 or W < 400:
        return refined, False

    ui_h = min(float(H), float(W) * (9.0 / 16.0))
    ui_w = ui_h * (16.0 / 9.0)
    x_off = (float(W) - ui_w) * 0.5

    # Choose search window strictly by zone_type so Ritual/Expedition NEVER slide onto Stash (x ~ 0.01*W)
    if zone.zone_type in ("ritual", "expedition"):
        sx0 = max(0, int(round(x_off + ui_w * 0.08)))
        sx1 = min(W, int(round(x_off + ui_w * 0.62)))
        sy0, sy1 = int(round(H * 0.08)), int(round(H * 0.90))
    elif zone.zone_type in ("stash", "stash_quad"):
        sx0 = max(0, int(round(x_off)))
        sx1 = min(W, int(round(x_off + ui_w * 0.42)))
        sy0, sy1 = int(round(H * 0.05)), int(round(H * 0.88))
    elif zone.zone_type == "inventory":
        sx0, sx1 = int(round(W * 0.42)), W
        sy0, sy1 = int(round(H * 0.35)), int(round(H * 0.96))
    else:
        sx0, sx1 = 0, W
        sy0, sy1 = 0, H

    if (sx1 - sx0) < 120 or (sy1 - sy0) < 120:
        return refined, False

    # Downscale search area to canonical H_work = 540 so 1080p/2K/4K have identical cell geometry
    scale = 540.0 / float(H)
    sw = max(64, int(round((sx1 - sx0) * scale)))
    sh = max(64, int(round((sy1 - sy0) * scale)))
    work_bgr = cv2.resize(screen_bgr[sy0:sy1, sx0:sx1], (sw, sh), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)

    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    dark_mask = (gray < 60.0).astype(np.float32)

    # Prefix sums for O(1) strip averaging
    cs_gx = np.zeros((sh + 1, sw), dtype=np.float32)
    cs_gx[1:, :] = np.cumsum(gx, axis=0)
    cs_gy = np.zeros((sh, sw + 1), dtype=np.float32)
    cs_gy[:, 1:] = np.cumsum(gy, axis=1)
    cs_dark = np.zeros((sh + 1, sw + 1), dtype=np.float32)
    cs_dark[1:, 1:] = np.cumsum(np.cumsum(dark_mask, axis=0), axis=1)

    # Expected cell size in work pixels (PoE 2 UI scales with min(H, W * 9/16))
    ui_h = min(float(H), float(W) * (9.0 / 16.0))
    base_cell_full = ui_h * (0.02446 if max(zone.cols, zone.rows) >= 20 else 0.04893)
    est_cell = base_cell_full * scale

    best_score = 0.0
    best_box: tuple[int, int, int, int] | None = None

    for cell in np.linspace(est_cell * 0.86, est_cell * 1.14, 7):
        gw_px = int(round(zone.cols * cell))
        gh_px = int(round(zone.rows * cell))
        if gw_px < zone.cols * 6 or gh_px < zone.rows * 6 or gw_px >= sw - 2 or gh_px >= sh - 2:
            continue

        x_offsets = np.rint(np.arange(0, zone.cols + 1) * cell).astype(int)
        y_offsets = np.rint(np.arange(0, zone.rows + 1) * cell).astype(int)
        y_offsets = np.clip(y_offsets, 0, gh_px - 1)
        max_x0 = sw - gw_px - 1
        max_y0 = sh - gh_px - 1
        if max_x0 <= 0 or max_y0 <= 0:
            continue

        y_step = max(3, int(round(cell * 0.22)))
        area = float(gw_px * gh_px)
        x0_arr = np.arange(max_x0 + 1, dtype=np.int32)

        for y0_w in range(0, max_y0 + 1, y_step):
            y1_w = y0_w + gh_px
            prof_x = (cs_gx[y1_w] - cs_gx[y0_w]) / float(gh_px)
            # Vectorized comb sum across all valid x0 (including outer borders)
            comb_x = np.zeros(max_x0 + 1, dtype=np.float32)
            for off in x_offsets:
                comb_x += prof_x[off : off + max_x0 + 1]

            # Vectorized dark-interior fraction for every x0 prevents 1-cell shift onto bright gameplay
            dark_sums = (
                cs_dark[y1_w, x0_arr + gw_px]
                - cs_dark[y0_w, x0_arr + gw_px]
                - cs_dark[y1_w, x0_arr]
                + cs_dark[y0_w, x0_arr]
            )
            dark_ratios = dark_sums / area
            valid_x = dark_ratios >= 0.32
            if not np.any(valid_x):
                continue

            x_scores = np.where(valid_x, comb_x * (0.35 + 0.65 * dark_ratios), -1.0)
            x0_w = int(np.argmax(x_scores))
            x1_w = x0_w + gw_px
            dark_ratio = float(dark_ratios[x0_w])

            med_x = max(1.0, float(np.median(prof_x[x0_w:x1_w])))
            rx_est = float(comb_x[x0_w]) / (max(1, len(x_offsets)) * med_x)
            if rx_est < 1.18:
                continue

            prof_y = (cs_gy[y0_w:y1_w, x1_w] - cs_gy[y0_w:y1_w, x0_w]) / float(gw_px)
            med_y = max(1.0, float(np.median(prof_y)))
            yr = max(1, y_step // 2)
            y_peaks = np.maximum.reduce([prof_y[np.clip(y_offsets + d, 0, gh_px - 1)] for d in range(-yr, yr + 1)])
            ry_est = float(y_peaks.mean()) / med_y
            if ry_est < 1.18:
                continue

            score = (min(rx_est, ry_est) + 0.25 * (rx_est + ry_est)) * (0.40 + 0.60 * dark_ratio)
            if score > best_score:
                best_score = score
                best_box = (x0_w, y0_w, gw_px, gh_px)

    if best_box is None:
        return refined, False

    bx, by, bw, bh = best_box
    cand = ScanZone(
        name=zone.name,
        x=sx0 + int(round(bx / scale)),
        y=sy0 + int(round(by / scale)),
        width=int(round(bw / scale)),
        height=int(round(bh / scale)),
        cols=zone.cols,
        rows=zone.rows,
        enabled=zone.enabled,
        zone_type=zone.zone_type,
    )
    snapped = refine_zone_grid(screen_bgr, cand)
    if is_panel_open(screen_bgr, snapped):
        return snapped, True
    return refined, False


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
    max_shift: int | None = None,
) -> tuple[float, float] | None:
    n = len(profile)
    step_min = max(10.0, est_step * 0.90)
    step_max = est_step * 1.10
    pad = max(10, int(round(est_step * 0.55))) if max_shift is None else max(6, int(max_shift))
    start_min = max(0, int(est_start - pad))
    start_max = min(n - 1, int(est_start + pad))
    if start_max < start_min:
        return None

    starts = np.arange(start_min, start_max + 1, dtype=np.int32)
    best_score = -1.0
    best_pair: tuple[float, float] | None = None

    for step in np.linspace(step_min, step_max, 41):
        span = int(round(step * count))
        valid_starts = starts[starts + span < n]
        if valid_starts.size == 0:
            continue
        offsets = np.rint(np.arange(count + 1) * step).astype(np.int32)
        # Vectorized evaluation across all candidate starts
        scores = profile[valid_starts[:, None] + offsets[None, :]].sum(axis=1)
        idx = int(np.argmax(scores))
        sc = float(scores[idx])
        if sc > best_score:
            best_score = sc
            best_pair = (float(valid_starts[idx]), float(step))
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
