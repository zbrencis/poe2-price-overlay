"""Fast batched-BLAS computer-vision item icon matcher for PoE 2 grids."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from .grid_detector import detect_occupied_cells, is_panel_open, locate_grid_zone, refine_zone_grid
from .models import DetectedItem, PriceEntry, ScanZone
from .pricing import PriceCatalog, icon_cache_path
from .stack_reader import StackSizeReader

logger = logging.getLogger(__name__)

# Canonical cell size for resolution-independent matching (sharp enough for dimmed Omens, fast with batched BLAS)
CELL_NORM_PX = 34


@dataclass
class _TemplateMeta:
    entry: PriceEntry
    mask: np.ndarray        # (th, tw) uint8 in {0, 255}
    alpha: np.ndarray       # (th, tw) uint8
    grad_mag: np.ndarray    # (th, tw) float32 Sobel gradient magnitude
    hsv_hist: np.ndarray    # unit-norm HSV foreground histogram
    fg_std: float           # foreground intensity/color standard deviation for contrast sanity


@dataclass
class _BatchedGroup:
    """All templates sharing identical (grid_w, grid_h, tw, th) packed for single-BLAS masked ZNCC."""

    grid_w: int
    grid_h: int
    tw: int
    th: int
    shifts: list[tuple[int, int]]
    metas: list[_TemplateMeta]
    t_mat: np.ndarray       # (N, 3 * th * tw) float32 per-channel zero-mean unit-norm masked BGR
    m_mat: np.ndarray       # (N, th * tw) float32 binary mask
    m_cnt: np.ndarray       # (N,) float32 foreground pixel count


def _infer_grid_dims(entry: PriceEntry, img_w: int, img_h: int) -> tuple[int, int]:
    """Infer PoE 2 grid cell footprint (gw, gh) from CDN metadata + icon aspect ratio."""
    gw, gh = entry.grid_w, entry.grid_h
    if gw > 1 or gh > 1:
        return (gw, gh)
    if img_w <= 0 or img_h <= 0:
        return (1, 1)
    ratio = img_h / float(img_w)
    if ratio >= 2.6:
        return (1, 3)
    if ratio >= 1.75:
        return (1, 2) if img_w < 100 else (2, 4)
    if ratio >= 1.32:
        return (2, 3)
    if ratio <= 0.62:
        return (2, 1)
    return (1, 1)


def _compute_fg_hsv_hist(bgr: np.ndarray, mask_u8: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], mask_u8, [18, 6], [0, 180, 0, 256])
    hist = hist.astype(np.float32).ravel()
    norm = float(np.linalg.norm(hist))
    if norm > 1e-6:
        hist /= norm
    return hist


def _compute_grad_mag(bgr_u8: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(bgr_u8, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return np.hypot(gx, gy)


def _compute_grad_zncc(patch_u8: np.ndarray, tpl_grad: np.ndarray, mask_u8: np.ndarray) -> float:
    """Zero-mean normalized cross-correlation of Sobel edge magnitudes inside the foreground mask.

    Rejects generic 'bright center + dark rim' false positives (e.g. a belt buckle or rare ring
    matching an Abyss eye icon) whose brightness correlates but whose actual edge structure does not.
    """
    m = mask_u8 > 0
    if int(m.sum()) < 24:
        return 1.0
    pg = _compute_grad_mag(patch_u8)[m]
    tg = tpl_grad[m]
    pg = pg - pg.mean()
    tg = tg - tg.mean()
    denom = float(np.linalg.norm(pg) * np.linalg.norm(tg))
    if denom < 1e-5:
        return 0.0
    return float(np.dot(pg, tg) / denom)


def _compute_border_leak(patch_u8: np.ndarray, alpha_u8: np.ndarray, is_stackable: bool) -> float:
    """Fraction of template-transparent outer pixels that contain bright item artwork in the patch.

    A genuine 1x1 item has dark PoE 2 slot background around its silhouette; a slice of a 2x1 belt
    or 2x3 weapon spills bright artwork straight across those transparent margins.
    """
    th, tw = alpha_u8.shape[:2]
    bg = alpha_u8 < 25
    if is_stackable:
        bg = bg.copy()
        bg[: int(th * 0.32), : int(tw * 0.40)] = False
        bg[int(th * 0.66) :, int(tw * 0.60) :] = False
    else:
        bg = bg.copy()
    # Ignore 1px outermost rim where grid borders may fall
    bg[0, :] = False
    bg[-1, :] = False
    bg[:, 0] = False
    bg[:, -1] = False
    if int(bg.sum()) < 20:
        return 0.0
    gray = patch_u8.mean(axis=2)
    return float((gray[bg] > 48.0).mean())


def _build_mask(alpha_res: np.ndarray, is_stackable: bool, gw: int, gh: int) -> np.ndarray:
    th, tw = alpha_res.shape[:2]
    mask = (alpha_res > 110).astype(np.uint8) * 255
    if gw == 1 and gh == 1 and is_stackable:
        # Mask out top-left stack count & bottom-right tablet uses/charges
        mask[: int(th * 0.30), : int(tw * 0.38)] = 0
        mask[int(th * 0.68) :, int(tw * 0.62) :] = 0
    return mask


class GridItemScanner:
    """Matches cached PoE 2 item icons against occupied grid slots using batched BLAS masked ZNCC."""

    def __init__(
        self,
        catalog: PriceCatalog,
        min_catalog_exalted: float = 0.0,
    ) -> None:
        self.catalog = catalog
        self.min_catalog_exalted = min_catalog_exalted
        self.groups: list[_BatchedGroup] = []
        self.stack_reader = StackSizeReader()
        self._build_templates()

    def _build_templates(self) -> None:
        self.groups.clear()
        grouped: dict[tuple[int, int, int, int], list[tuple[_TemplateMeta, np.ndarray, np.ndarray, float]]] = {}
        candidates = self.catalog.visual_candidates(min_exalted=self.min_catalog_exalted)

        loaded = 0
        for entry in candidates:
            path = icon_cache_path(entry.icon_url, self.catalog.icon_dir)
            if not path.exists():
                continue
            rgba = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
            if rgba is None or rgba.ndim != 3:
                continue
            if rgba.shape[2] == 3:
                bgr = rgba
                alpha = np.full((rgba.shape[0], rgba.shape[1]), 255, dtype=np.uint8)
            else:
                bgr = rgba[:, :, :3]
                alpha = rgba[:, :, 3]

            gw, gh = _infer_grid_dims(entry, bgr.shape[1], bgr.shape[0])
            base_w, base_h = gw * CELL_NORM_PX, gh * CELL_NORM_PX

            # 1x1 uses 2 scales (poe.ninja webp vs poecdn png framing); multi-cell poecdn icons are uniform
            scales = (0.94, 0.88) if (gw == 1 and gh == 1) else (0.94,)
            any_added = False
            for sc in scales:
                tw = max(14, int(round(base_w * sc)))
                th = max(14, int(round(base_h * sc)))
                t_bgr = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
                t_a = cv2.resize(alpha, (tw, th), interpolation=cv2.INTER_AREA)
                t_mask = _build_mask(t_a, entry.is_stackable, gw, gh)
                m_f = (t_mask > 0).astype(np.float32)
                m_cnt = float(m_f.sum())
                if m_cnt < 30.0:
                    continue

                bf = t_bgr.astype(np.float32)
                ch_mean = (bf * m_f[:, :, None]).sum(axis=(0, 1), keepdims=True) / m_cnt
                t_zm = (bf - ch_mean) * m_f[:, :, None]
                t_norm = float(np.linalg.norm(t_zm))
                if t_norm < 1e-4:
                    continue

                meta = _TemplateMeta(
                    entry=entry,
                    mask=t_mask,
                    alpha=t_a,
                    grad_mag=_compute_grad_mag(t_bgr),
                    hsv_hist=_compute_fg_hsv_hist(t_bgr, t_mask),
                    fg_std=float(t_bgr[t_mask > 0].std()),
                )
                grouped.setdefault((gw, gh, tw, th), []).append(
                    (meta, (t_zm / t_norm).ravel(), m_f.ravel(), m_cnt)
                )
                any_added = True

            if any_added:
                loaded += 1

        # Order larger multi-cell shapes first
        for (gw, gh, tw, th), rows in sorted(
            grouped.items(),
            key=lambda kv: (kv[0][0] * kv[0][1], kv[0][1], kv[0][0], kv[0][2]),
            reverse=True,
        ):
            ph, pw = gh * CELL_NORM_PX, gw * CELL_NORM_PX
            dx_max, dy_max = pw - tw, ph - th
            step_x = 1 if dx_max <= 2 else max(1, dx_max // 2)
            step_y = 1 if dy_max <= 2 else max(1, dy_max // 2)
            xs = list(range(0, dx_max + 1, step_x))
            ys = list(range(0, dy_max + 1, step_y))
            if dx_max not in xs:
                xs.append(dx_max)
            if dy_max not in ys:
                ys.append(dy_max)
            shifts = [(x, y) for y in ys for x in xs]

            self.groups.append(
                _BatchedGroup(
                    grid_w=gw,
                    grid_h=gh,
                    tw=tw,
                    th=th,
                    shifts=shifts,
                    metas=[r[0] for r in rows],
                    t_mat=np.vstack([r[1] for r in rows]).astype(np.float32),
                    m_mat=np.vstack([r[2] for r in rows]).astype(np.float32),
                    m_cnt=np.array([r[3] for r in rows], dtype=np.float32),
                )
            )

        logger.info("Prepared %d CV templates across %d batched BLAS groups", loaded, len(self.groups))

    @property
    def template_count(self) -> int:
        return sum(len(g.metas) for g in self.groups)

    def scan_zone(
        self,
        screen_bgr: np.ndarray,
        zone: ScanZone,
        match_threshold: float = 0.68,
        min_exalted: float = 0.0,
        refine_grid: bool = True,
        check_open: bool = True,
        read_stacks: bool = True,
        mark_best_pick: bool = False,
        auto_locate: bool = True,
    ) -> tuple[ScanZone, list[DetectedItem]]:
        """Scan a calibrated grid zone and return (refined_zone, matched_items)."""
        if not zone.enabled:
            return zone, []

        if refine_grid and auto_locate:
            rz, panel_open = locate_grid_zone(screen_bgr, zone)
            if check_open and not panel_open:
                return rz, []
        else:
            rz = refine_zone_grid(screen_bgr, zone) if refine_grid else zone
            if check_open and not is_panel_open(screen_bgr, rz):
                return rz, []

        occupied = detect_occupied_cells(screen_bgr, rz)
        if not occupied.any():
            return rz, []

        H, W = screen_bgr.shape[:2]
        x_start = max(0, rz.x)
        y_start = max(0, rz.y)
        x_end = min(W, rz.x + rz.width)
        y_end = min(H, rz.y + rz.height)
        if (x_end - x_start) < 24 or (y_end - y_start) < 24:
            return rz, []

        # Resize the entire grid region ONCE into canonical CELL_NORM_PX coordinates
        zone_u8 = cv2.resize(
            screen_bgr[y_start:y_end, x_start:x_end],
            (rz.cols * CELL_NORM_PX, rz.rows * CELL_NORM_PX),
            interpolation=cv2.INTER_AREA,
        )
        zone_f = zone_u8.astype(np.float32)
        zone_sq = (zone_f * zone_f).sum(axis=2)

        # (gw, gh, r, c) -> (best_comb, second_comb, grad_z, hist_sim, leak, raw_z, std_ratio, entry, dimmed, dimmed_ritual)
        best_by_win: dict[
            tuple[int, int, int, int],
            tuple[float, float, float, float, float, float, float, PriceEntry, bool, bool],
        ] = {}

        for grp in self.groups:
            gw, gh, tw, th = grp.grid_w, grp.grid_h, grp.tw, grp.th
            win_rc = [
                (r, c)
                for r in range(rz.rows - gh + 1)
                for c in range(rz.cols - gw + 1)
                if occupied[r : r + gh, c : c + gw].all()
            ]
            if not win_rc:
                continue

            shifts = grp.shifts
            n_shifts = len(shifts)
            n_wins = len(win_rc)
            m_tot = n_wins * n_shifts
            area = th * tw

            p_bgr = np.empty((area * 3, m_tot), dtype=np.float32)
            p_c0 = np.empty((area, m_tot), dtype=np.float32)
            p_c1 = np.empty((area, m_tot), dtype=np.float32)
            p_c2 = np.empty((area, m_tot), dtype=np.float32)
            p_sq = np.empty((area, m_tot), dtype=np.float32)

            col_i = 0
            for r, c in win_rc:
                by = r * CELL_NORM_PX
                bx = c * CELL_NORM_PX
                for dx, dy in shifts:
                    sl = zone_f[by + dy : by + dy + th, bx + dx : bx + dx + tw]
                    p_bgr[:, col_i] = sl.ravel()
                    p_c0[:, col_i] = sl[:, :, 0].ravel()
                    p_c1[:, col_i] = sl[:, :, 1].ravel()
                    p_c2[:, col_i] = sl[:, :, 2].ravel()
                    p_sq[:, col_i] = zone_sq[by + dy : by + dy + th, bx + dx : bx + dx + tw].ravel()
                    col_i += 1

            # Exact masked per-channel TM_CCOEFF_NORMED across ALL templates & ALL windows in 1 BLAS pass
            num = grp.t_mat @ p_bgr
            s0 = grp.m_mat @ p_c0
            s1 = grp.m_mat @ p_c1
            s2 = grp.m_mat @ p_c2
            sq = grp.m_mat @ p_sq
            var = sq - (s0 * s0 + s1 * s1 + s2 * s2) / grp.m_cnt[:, None]
            zncc = num / np.sqrt(np.maximum(var, 1e-6))
            zncc = zncc.reshape(len(grp.metas), n_wins, n_shifts)

            max_z = zncc.max(axis=2)
            arg_s = zncc.argmax(axis=2)

            k_top = min(5, len(grp.metas))
            for wi, (r, c) in enumerate(win_rc):
                col_z = max_z[:, wi]
                top_idxs = np.argpartition(col_z, -k_top)[-k_top:]
                top_idxs = top_idxs[np.argsort(col_z[top_idxs])[::-1]]
                if float(col_z[top_idxs[0]]) < 0.50:
                    continue

                by = r * CELL_NORM_PX
                bx = c * CELL_NORM_PX
                mean_b = float(zone_f[by : by + gh * CELL_NORM_PX, bx : bx + gw * CELL_NORM_PX].mean())
                dimmed_ritual = rz.zone_type == "ritual" and mean_b < 46.0
                dimmed = mean_b < 48.0

                key = (gw, gh, r, c)
                cur = best_by_win.get(key)

                for ti_np in top_idxs:
                    ti = int(ti_np)
                    zv = float(col_z[ti])
                    if not np.isfinite(zv) or zv < 0.50:
                        continue
                    meta = grp.metas[ti]
                    dx, dy = shifts[int(arg_s[ti, wi])]
                    sl_u8 = zone_u8[by + dy : by + dy + th, bx + dx : bx + dx + tw]
                    hist_sim = float(np.dot(_compute_fg_hsv_hist(sl_u8, meta.mask), meta.hsv_hist))
                    comb = zv if dimmed_ritual else (0.88 * zv + 0.12 * hist_sim)

                    if cur is None or comb > cur[0]:
                        sec = (
                            cur[0]
                            if (cur is not None and cur[7].name != meta.entry.name)
                            else (cur[1] if cur is not None else 0.0)
                        )
                        gz = _compute_grad_zncc(sl_u8, meta.grad_mag, meta.mask)
                        leak = (
                            _compute_border_leak(sl_u8, meta.alpha, meta.entry.is_stackable)
                            if (gw == 1 and gh == 1)
                            else 0.0
                        )
                        p_fg_std = float(sl_u8[meta.mask > 0].std()) if (gw == 1 and gh == 1) else meta.fg_std
                        std_ratio = p_fg_std / max(1.0, meta.fg_std)
                        cur = (comb, sec, gz, hist_sim, leak, zv, std_ratio, meta.entry, dimmed, dimmed_ritual)
                    elif meta.entry.name != cur[7].name and comb > cur[1]:
                        cur = (cur[0], comb, cur[2], cur[3], cur[4], cur[5], cur[6], cur[7], cur[8], cur[9])

                if cur is not None:
                    best_by_win[key] = cur

        cw = rz.cell_width
        ch = rz.cell_height
        raw_matches: list[DetectedItem] = []

        for (gw, gh, r, c), (
            comb,
            sec,
            gz,
            hist_sim,
            leak,
            raw_z,
            std_ratio,
            entry,
            dimmed,
            dimmed_ritual,
        ) in best_by_win.items():
            eff_thresh = match_threshold if (gw * gh) == 1 else max(0.60, match_threshold - 0.05)
            margin = comb - sec

            # Unaffordable dimmed Ritual Favours items: pure ZNCC + edge sanity (or clear Ritual Omen separation)
            is_dimmed_ritual_match = dimmed_ritual and (
                (comb >= 0.65 and gz >= 0.30)
                or (entry.category == "Ritual" and comb >= 0.55 and margin >= 0.10)
            )

            if comb < eff_thresh and not is_dimmed_ritual_match:
                continue

            if (gw * gh) == 1 and not is_dimmed_ritual_match:
                # Color sanity check against random Rare rings/amulets
                if comb < 0.78 and hist_sim < 0.35:
                    continue
                # Contrast sanity check rejects pitch-dark/tooltip-dimmed rings matching bright icons like Ulaman's Gaze
                if std_ratio < 0.35 and raw_z < 0.88:
                    continue
                # Sobel edge-structure check eliminates generic bright-center false positives (e.g. Ulaman's Gaze on belts/rings)
                if gz < 0.34 and raw_z < 0.84:
                    continue
                # Transparent-margin check prevents matching a 1x1 icon onto a slice of a 2x1 belt or 2x3 weapon
                if leak > 0.45 and raw_z < 0.85:
                    continue

            x0 = max(0, int(round(rz.x + c * cw)))
            y0 = max(0, int(round(rz.y + r * ch)))
            x1 = min(W, int(round(rz.x + (c + gw) * cw)))
            y1 = min(H, int(round(rz.y + (r + gh) * ch)))
            if (x1 - x0) < 12 or (y1 - y0) < 12:
                continue

            stack_sz = 1
            if read_stacks and gw == 1 and gh == 1 and entry.is_multipliable_stack:
                stack_sz = self.stack_reader.read_stack_size(screen_bgr[y0:y1, x0:x1])

            raw_matches.append(
                DetectedItem(
                    zone_name=rz.name,
                    col=c,
                    row=r,
                    grid_w=gw,
                    grid_h=gh,
                    screen_x=x0,
                    screen_y=y0,
                    screen_w=x1 - x0,
                    screen_h=y1 - y0,
                    entry=entry,
                    confidence=comb,
                    stack_size=stack_sz,
                    dimmed=dimmed,
                )
            )

        # Greedy cell-level NMS (prefer higher score, with tie-breaker bonus for multi-cell matches)
        raw_matches.sort(
            key=lambda d: d.confidence + 0.04 * min(3, d.grid_w * d.grid_h - 1),
            reverse=True,
        )
        claimed = np.zeros((rz.rows, rz.cols), dtype=bool)
        accepted: list[DetectedItem] = []

        for det in raw_matches:
            if claimed[det.row : det.row + det.grid_h, det.col : det.col + det.grid_w].any():
                continue
            claimed[det.row : det.row + det.grid_h, det.col : det.col + det.grid_w] = True
            if det.total_exalted >= min_exalted:
                accepted.append(det)

        if mark_best_pick and accepted:
            top = max(accepted, key=lambda d: d.total_exalted)
            if top.total_exalted >= 5.0:
                top.is_best_pick = True

        accepted.sort(key=lambda d: (d.row, d.col))
        return rz, accepted
