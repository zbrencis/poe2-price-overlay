"""Zero-dependency computer-vision stack-size digit reader for PoE 2 cells."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

_DIGIT_W = 14
_DIGIT_H = 20

_FONT_CANDIDATES = [
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]


def _render_digit_templates() -> dict[str, list[np.ndarray]]:
    """Pre-render crisp binary digit glyphs ('0'..'9') from available system sans fonts."""
    fonts: list[ImageFont.FreeTypeFont] = []
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                fonts.append(ImageFont.truetype(path, 26))
                if len(fonts) >= 2:
                    break
            except Exception:
                pass

    templates: dict[str, list[np.ndarray]] = {str(d): [] for d in range(10)}
    if not fonts:
        # Fallback to Pillow default bitmap font
        fonts = [ImageFont.load_default()]  # type: ignore[list-item]

    for font in fonts:
        for ch in "0123456789":
            canvas = Image.new("L", (40, 44), 0)
            draw = ImageDraw.Draw(canvas)
            draw.text((6, 4), ch, font=font, fill=255)
            arr = np.array(canvas)
            ys, xs = np.where(arr > 80)
            if len(xs) == 0 or len(ys) == 0:
                continue
            crop = arr[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
            norm = _fit_glyph(crop)
            templates[ch].append(norm)
    return templates


def _fit_glyph(gray_crop: np.ndarray) -> np.ndarray:
    """Normalize a single digit glyph into a fixed (_DIGIT_H x _DIGIT_W) float32 image preserving aspect ratio."""
    h, w = gray_crop.shape[:2]
    scale = min((_DIGIT_W - 2) / max(1, w), (_DIGIT_H - 2) / max(1, h))
    nw = max(2, int(round(w * scale)))
    nh = max(2, int(round(h * scale)))
    resized = cv2.resize(gray_crop, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((_DIGIT_H, _DIGIT_W), dtype=np.float32)
    ox = (_DIGIT_W - nw) // 2
    oy = (_DIGIT_H - nh) // 2
    canvas[oy : oy + nh, ox : ox + nw] = resized.astype(np.float32) / 255.0
    return canvas


class StackSizeReader:
    """Reads PoE 2 top-left stack counts (e.g. 20, 15, 5, 1) directly from 1x1 item patches."""

    def __init__(self) -> None:
        self._templates = _render_digit_templates()

    def read_stack_size(self, cell_bgr: np.ndarray, min_confidence: float = 0.62) -> int:
        """Return detected stack count (>= 1). Safely returns 1 when no confident number > 1 is found."""
        ch, cw = cell_bgr.shape[:2]
        if cw < 24 or ch < 24:
            return 1

        # PoE 2 stack counts sit in the top-left corner of the 1x1 cell
        roi = cell_bgr[: max(12, int(ch * 0.36)), : max(14, int(cw * 0.56))]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        # Crisp white/cream stack digits: high Value, low Saturation
        val = hsv[:, :, 2]
        sat = hsv[:, :, 1]
        mask = ((val >= 175) & (sat <= 65)).astype(np.uint8) * 255

        # Reject bright glowing item artwork flooding the whole corner
        if float((mask > 0).mean()) > 0.42:
            return 1

        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if num_labels <= 1:
            return 1

        rh, rw = roi.shape[:2]
        min_h = max(6, int(ch * 0.14))
        max_h = max(12, int(ch * 0.31))
        min_w = 2
        max_w = max(8, int(cw * 0.24))

        # Collect candidate digit boxes
        boxes: list[tuple[int, int, int, int]] = []
        for idx in range(1, num_labels):
            x = int(stats[idx, cv2.CC_STAT_LEFT])
            y = int(stats[idx, cv2.CC_STAT_TOP])
            w = int(stats[idx, cv2.CC_STAT_WIDTH])
            h = int(stats[idx, cv2.CC_STAT_HEIGHT])
            area = int(stats[idx, cv2.CC_STAT_AREA])
            if not (min_h <= h <= max_h and min_w <= w <= max_w):
                continue
            if area < 8:
                continue
            # Must be near top of cell (stack text baseline)
            if y > int(rh * 0.40):
                continue
            # Aspect ratio sanity for digits (thin '1' up to wide '0'/'8')
            if (w / float(h)) > 1.05:
                continue
            boxes.append((x, y, w, h))

        if not boxes:
            return 1

        boxes.sort(key=lambda b: b[0])

        # Keep only the contiguous left-aligned digit group sharing a horizontal baseline
        grouped = [boxes[0]]
        for bx in boxes[1:]:
            prev = grouped[-1]
            gap = bx[0] - (prev[0] + prev[2])
            if gap <= max(5, int(cw * 0.10)) and abs(bx[1] - prev[1]) <= 4 and abs(bx[3] - prev[3]) <= 4:
                grouped.append(bx)
            else:
                break

        # Must start near left edge of cell (stack numbers are left-aligned at x <= 14% cell width)
        if grouped[0][0] > max(8, int(cw * 0.16)):
            return 1
        if len(grouped) > 4:
            return 1

        digits: list[str] = []
        confs: list[float] = []
        for (x, y, w, h) in grouped:
            crop = val[y : y + h, x : x + w]
            # Preserve crisp foreground intensity inside the detected mask
            crop_bin = np.where(mask[y : y + h, x : x + w] > 0, crop, 0)
            glyph = _fit_glyph(crop_bin)

            # Thin tall stroke heuristic strongly favors '1'
            aspect = w / float(h)
            best_ch = ""
            best_sc = -1.0
            for ch_digit, tlist in self._templates.items():
                for tpl in tlist:
                    sc = _cosine_corr(glyph, tpl)
                    if ch_digit == "1" and aspect < 0.36:
                        sc += 0.08
                    elif ch_digit != "1" and aspect < 0.30:
                        sc -= 0.12
                    if sc > best_sc:
                        best_sc = sc
                        best_ch = ch_digit

            if best_sc < min_confidence:
                return 1
            digits.append(best_ch)
            confs.append(best_sc)

        text = "".join(digits)
        if not text.isdigit():
            return 1
        value = int(text)
        if 1 <= value <= 5000:
            return value
        return 1


def _cosine_corr(a: np.ndarray, b: np.ndarray) -> float:
    af = a.ravel() - float(a.mean())
    bf = b.ravel() - float(b.mean())
    na = float(np.linalg.norm(af))
    nb = float(np.linalg.norm(bf))
    if na < 1e-5 or nb < 1e-5:
        return 0.0
    return float(np.dot(af, bf)) / (na * nb)
