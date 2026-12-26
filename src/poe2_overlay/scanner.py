"""Fast coarse-to-fine computer-vision item icon matcher for PoE 2 grids."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from .grid_detector import detect_occupied_cells, is_panel_open, refine_zone_grid
from .models import DetectedItem, PriceEntry, ScanZone
from .pricing import PriceCatalog, icon_cache_path
from .stack_reader import StackSizeReader

logger = logging.getLogger(__name__)

# Canonical cell size for resolution-independent matching (fast + accurate at 1080p/1440p/4K)
CELL_NORM_PX = 34
COARSE_CELL_PX = 20


@dataclass
class _ScaleVariant:
    scale: float
    bgr: np.ndarray     # (th, tw, 3) uint8
    mask: np.ndarray    # (th, tw) uint8 in {0, 255}


@dataclass
class _PreparedTemplate:
    entry: PriceEntry
    grid_w: int
    grid_h: int
    variants: list[_ScaleVariant]
    hsv_hist: np.ndarray
    coarse_vec: np.ndarray  # unit-norm masked BGR vector at COARSE_CELL_PX


@dataclass
class _ShapeBucket:
    grid_w: int
    grid_h: int
    templates: list[_PreparedTemplate]
    coarse_matrix: np.ndarray  # (N, D) float32 for single-BLAS coarse pre-filtering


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


def _build_mask(alpha_res: np.ndarray, is_stackable: bool, gw: int, gh: int) -> np.ndarray:
    th, tw = alpha_res.shape[:2]
    mask = (alpha_res > 110).astype(np.uint8) * 255
    if gw == 1 and gh == 1 and is_stackable:
        # Mask out top-left stack count & bottom-right tablet uses/charges
        mask[: int(th * 0.30), : int(tw * 0.38)] = 0
        mask[int(th * 0.68) :, int(tw * 0.62) :] = 0
    return mask


class GridItemScanner:
    """Matches cached PoE 2 item icons against occupied grid slots in a screenshot."""

    def __init__(
        self,
        catalog: PriceCatalog,
        min_catalog_exalted: float = 0.0,
    ) -> None:
        self.catalog = catalog
        self.min_catalog_exalted = min_catalog_exalted
        self.buckets: dict[tuple[int, int], _ShapeBucket] = {}
        self.stack_reader = StackSizeReader()
        self._build_templates()

    def _build_templates(self) -> None:
        self.buckets.clear()
        grouped: dict[tuple[int, int], list[_PreparedTemplate]] = {}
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
            variants: list[_ScaleVariant] = []
            for sc in scales:
                tw = max(14, int(round(base_w * sc)))
                th = max(14, int(round(base_h * sc)))
                t_bgr = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA)
                t_a = cv2.resize(alpha, (tw, th), interpolation=cv2.INTER_AREA)
                t_mask = _build_mask(t_a, entry.is_stackable, gw, gh)
                if int((t_mask > 0).sum()) < 30:
                    continue
                variants.append(_ScaleVariant(scale=sc, bgr=t_bgr, mask=t_mask))

            if not variants:
                continue

            # Coarse feature vector at COARSE_CELL_PX for fast BLAS pre-filtering
            cw_px, ch_px = gw * COARSE_CELL_PX, gh * COARSE_CELL_PX
            c_bgr = cv2.resize(bgr, (cw_px, ch_px), interpolation=cv2.INTER_AREA).astype(np.float32)
            c_a = cv2.resize(alpha, (cw_px, ch_px), interpolation=cv2.INTER_AREA)
            c_mask = (_build_mask(c_a, entry.is_stackable, gw, gh) > 0).astype(np.float32)[:, :, None]
            ms = float(c_mask.sum())
            if ms < 12:
                continue
            slot_bg = np.array([[[28.0, 14.0, 10.0]]], dtype=np.float32)
            c_comp = c_bgr * c_mask + slot_bg * (1.0 - c_mask)
            c_means = c_comp.mean(axis=(0, 1), keepdims=True)
            c_vec = (c_comp - c_means).ravel()
            c_norm = float(np.linalg.norm(c_vec))
            if c_norm < 1e-4:
                continue
            c_vec /= c_norm

            hsv_hist = _compute_fg_hsv_hist(variants[0].bgr, variants[0].mask)

            grouped.setdefault((gw, gh), []).append(
                _PreparedTemplate(
                    entry=entry,
                    grid_w=gw,
                    grid_h=gh,
                    variants=variants,
                    hsv_hist=hsv_hist,
                    coarse_vec=c_vec,
                )
            )
            loaded += 1

        for shape, tpls in grouped.items():
            mat = np.vstack([t.coarse_vec for t in tpls]).astype(np.float32)
            self.buckets[shape] = _ShapeBucket(
                grid_w=shape[0],
                grid_h=shape[1],
                templates=tpls,
                coarse_matrix=mat,
            )

        logger.info("Prepared %d CV templates across %d grid shapes", loaded, len(self.buckets))

    def scan_zone(
        self,
        screen_bgr: np.ndarray,
        zone: ScanZone,
        match_threshold: float = 0.68,
        min_exalted: float = 0.0,
        refine_grid: bool = True,
        check_open: bool = True,
        read_stacks: bool = True,
        mark_best_pick: bool = True,
    ) -> tuple[ScanZone, list[DetectedItem]]:
        """Scan a calibrated grid zone and return (refined_zone, matched_items)."""
        if not zone.enabled:
            return zone, []

        rz = refine_zone_grid(screen_bgr, zone) if refine_grid else zone
        if check_open and not is_panel_open(screen_bgr, rz):
            return rz, []

        occupied = detect_occupied_cells(screen_bgr, rz)
        if not occupied.any():
            return rz, []

        H, W = screen_bgr.shape[:2]
        cw = rz.cell_width
        ch = rz.cell_height

        raw_matches: list[DetectedItem] = []
        shapes = sorted(self.buckets.keys(), key=lambda s: (s[0] * s[1], s[1], s[0]), reverse=True)

        for shape in shapes:
            bucket = self.buckets[shape]
            gw, gh = shape
            norm_w, norm_h = gw * CELL_NORM_PX, gh * CELL_NORM_PX
            coarse_w, coarse_h = gw * COARSE_CELL_PX, gh * COARSE_CELL_PX

            for r in range(rz.rows - gh + 1):
                for c in range(rz.cols - gw + 1):
                    if not occupied[r : r + gh, c : c + gw].all():
                        continue

                    x0 = max(0, int(round(rz.x + c * cw)))
                    y0 = max(0, int(round(rz.y + r * ch)))
                    x1 = min(W, int(round(rz.x + (c + gw) * cw)))
                    y1 = min(H, int(round(rz.y + (r + gh) * ch)))
                    if (x1 - x0) < 12 or (y1 - y0) < 12:
                        continue

                    patch_raw = screen_bgr[y0:y1, x0:x1]
                    patch_norm = cv2.resize(patch_raw, (norm_w, norm_h), interpolation=cv2.INTER_AREA)

                    mean_brightness = float(patch_norm.mean())
                    dimmed_ritual = (rz.zone_type == "ritual" and mean_brightness < 46.0)
                    best_tpl, best_score, second_score, best_hist = self._match_patch_bucket(
                        patch_norm,
                        bucket,
                        coarse_w,
                        coarse_h,
                        zone_type=rz.zone_type,
                        ignore_color=dimmed_ritual,
                    )
                    if best_tpl is None:
                        continue

                    dimmed = mean_brightness < 48.0
                    eff_thresh = match_threshold if (gw * gh) == 1 else max(0.60, match_threshold - 0.05)

                    # On dimmed/desaturated unaffordable Ritual Favours items, score is pure ZNCC:
                    # accept >= 0.65 directly OR >= 0.55 when clearly separated from runner-up (>= 0.10 margin)
                    margin = best_score - second_score
                    is_dimmed_ritual_match = dimmed_ritual and (
                        best_score >= 0.65 or (best_score >= 0.55 and margin >= 0.10)
                    )

                    if best_score < eff_thresh and not is_dimmed_ritual_match:
                        continue

                    # Prevent Rare rings/amulets from falsely matching 1x1 Abyss/Currency icons with poor color agreement
                    if (gw * gh) == 1 and best_score < 0.78 and best_hist < 0.35 and not is_dimmed_ritual_match:
                        continue

                    stack_sz = 1
                    if read_stacks and gw == 1 and gh == 1 and best_tpl.entry.is_multipliable_stack:
                        stack_sz = self.stack_reader.read_stack_size(patch_raw)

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
                            entry=best_tpl.entry,
                            confidence=best_score,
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

    def _match_patch_bucket(
        self,
        patch_norm: np.ndarray,
        bucket: _ShapeBucket,
        coarse_w: int,
        coarse_h: int,
        zone_type: str = "generic",
        ignore_color: bool = False,
    ) -> tuple[Optional[_PreparedTemplate], float, float, float]:
        """Two-stage matcher: fast BLAS shortlist -> exact multi-scale masked TM_CCOEFF_NORMED."""
        n_tpl = len(bucket.templates)
        if n_tpl == 0:
            return None, 0.0, 0.0, 0.0

        shortlist_k = 64 if (bucket.grid_w == 1 and bucket.grid_h == 1) else 16
        if n_tpl > shortlist_k:
            c_patch = cv2.resize(patch_norm, (coarse_w, coarse_h), interpolation=cv2.INTER_AREA).astype(np.float32)
            c_means = c_patch.mean(axis=(0, 1), keepdims=True)
            p_vec = (c_patch - c_means).ravel()
            p_norm = float(np.linalg.norm(p_vec))
            if p_norm < 1e-4:
                return None, 0.0, 0.0, 0.0
            p_vec /= p_norm
            coarse_scores = bucket.coarse_matrix @ p_vec
            top_idxs = set(int(i) for i in np.argpartition(coarse_scores, -shortlist_k)[-shortlist_k:])
            # Always evaluate all Ritual Omens in Ritual Favours so dimmed Omens are never dropped by shortlist
            if zone_type == "ritual" and bucket.grid_w == 1 and bucket.grid_h == 1:
                for idx, tpl in enumerate(bucket.templates):
                    if tpl.entry.category == "Ritual":
                        top_idxs.add(idx)
            shortlist = [bucket.templates[i] for i in top_idxs]
        else:
            shortlist = bucket.templates

        # Stage 2: Exact multi-scale alpha-masked OpenCV ZNCC + HSV color sanity check
        best_tpl: Optional[_PreparedTemplate] = None
        best_score = 0.0
        second_score = 0.0
        best_hist = 0.0

        for tpl in shortlist:
            best_zncc = 0.0
            best_loc = (0, 0)
            best_var = tpl.variants[0]
            for var in tpl.variants:
                res = cv2.matchTemplate(patch_norm, var.bgr, cv2.TM_CCOEFF_NORMED, mask=var.mask)
                _, maxv, _, maxloc = cv2.minMaxLoc(res)
                if np.isfinite(maxv) and maxv > best_zncc:
                    best_zncc = float(maxv)
                    best_loc = maxloc
                    best_var = var

            if best_zncc < 0.48:
                continue

            lx, ly = best_loc
            vh, vw = best_var.bgr.shape[:2]
            aligned = patch_norm[ly : ly + vh, lx : lx + vw]
            phist = _compute_fg_hsv_hist(aligned, best_var.mask)
            hist_sim = float(np.dot(phist, tpl.hsv_hist))

            # Unaffordable Ritual items are desaturated by PoE 2, so don't penalize them with color hist
            combined = best_zncc if ignore_color else (0.88 * best_zncc + 0.12 * hist_sim)
            if combined > best_score:
                second_score = best_score
                best_score = combined
                best_tpl = tpl
                best_hist = hist_sim
            elif combined > second_score:
                second_score = combined

        return best_tpl, best_score, second_score, best_hist
