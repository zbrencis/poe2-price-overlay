"""Headless Pillow/OpenCV preview renderer for offline testing and verification."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .models import ClipboardPriceResult, DetectedItem, ScanZone, format_price

TIER_PALETTE_RGBA: dict[str, tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]] = {
    "divine": ((127, 29, 29, 236), (251, 191, 36, 255), (254, 240, 138, 255)),
    "high": ((120, 53, 15, 232), (245, 158, 11, 255), (254, 243, 199, 255)),
    "mid": ((30, 41, 59, 230), (234, 179, 8, 255), (253, 224, 71, 255)),
    "low": ((15, 23, 42, 222), (100, 116, 139, 240), (226, 232, 240, 255)),
}


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def render_overlay_on_image(
    screen_bgr: np.ndarray,
    zones: list[ScanZone],
    detections: list[DetectedItem],
    hover_result: Optional[ClipboardPriceResult] = None,
    display_unit: str = "auto",
    show_item_names: bool = True,
) -> np.ndarray:
    """Render PoE 2 v2 overlay price badges, stack counts, and best-pick tags onto a BGR screenshot."""
    rgb = cv2.cvtColor(screen_bgr, cv2.COLOR_BGR2RGB)
    base = Image.fromarray(rgb).convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    f_header = _load_font(15, bold=True)
    f_price_lg = _load_font(14, bold=True)
    f_price_sm = _load_font(11, bold=True)
    f_name = _load_font(10, bold=False)
    f_top = _load_font(10, bold=True)

    by_zone: dict[str, list[DetectedItem]] = {}
    for d in detections:
        by_zone.setdefault(d.zone_name, []).append(d)

    for z in zones:
        items = by_zone.get(z.name, [])
        if not items:
            continue
        tot_ex = sum(i.total_exalted for i in items)
        tot_div = sum(i.total_divine for i in items)
        tot_lbl, _ = format_price(tot_ex, tot_div, display_unit=display_unit)
        txt = f" {z.name} · {len(items)} items · Total: {tot_lbl} "
        bbox = draw.textbbox((0, 0), txt, font=f_header)
        tw, th = bbox[2] - bbox[0] + 16, bbox[3] - bbox[1] + 10
        rx, ry = z.x, max(6, z.y - th - 6)
        draw.rounded_rectangle([rx, ry, rx + tw, ry + th], radius=6, fill=(11, 15, 25, 232), outline=(201, 162, 91, 240), width=2)
        draw.text((rx + 8, ry + 4), txt, font=f_header, fill=(243, 232, 200, 255))

    for det in detections:
        price_text, tier = format_price(det.total_exalted, det.total_divine, display_unit=display_unit)
        bg_rgba, border_rgba, text_rgba = TIER_PALETTE_RGBA.get(tier, TIER_PALETTE_RGBA["low"])
        if det.is_best_pick:
            border_rgba = (251, 191, 36, 255)

        if tier in ("divine", "high", "mid") or det.is_best_pick:
            bw = 3 if (tier == "divine" or det.is_best_pick) else 2
            draw.rounded_rectangle(
                [det.screen_x + 1, det.screen_y + 1, det.screen_x + det.screen_w - 1, det.screen_y + det.screen_h - 1],
                radius=4,
                outline=border_rgba,
                width=bw,
            )

        pill_text = price_text if det.stack_size <= 1 else f"{price_text} x{det.stack_size}"
        pfont = f_price_lg if det.grid_w >= 2 else f_price_sm
        tb = draw.textbbox((0, 0), pill_text, font=pfont)
        pw = max(tb[2] - tb[0] + 10, 38)
        ph = tb[3] - tb[1] + 7
        px = int(det.screen_x + (det.screen_w - pw) / 2)
        py = int(det.screen_y + det.screen_h - ph - 3)
        draw.rounded_rectangle([px, py, px + pw, py + ph], radius=5, fill=bg_rgba, outline=border_rgba, width=1)
        draw.text((px + (pw - (tb[2] - tb[0])) / 2, py + 2), pill_text, font=pfont, fill=text_rgba)

        if det.is_best_pick:
            tag = "TOP"
            tb2 = draw.textbbox((0, 0), tag, font=f_top)
            nw, nh = tb2[2] - tb2[0] + 10, tb2[3] - tb2[1] + 5
            nx = int(det.screen_x + (det.screen_w - nw) / 2)
            ny = max(2, det.screen_y - nh // 2)
            draw.rounded_rectangle([nx, ny, nx + nw, ny + nh], radius=4, fill=(127, 29, 29, 240), outline=(251, 191, 36, 255), width=1)
            draw.text((nx + 5, ny + 1), tag, font=f_top, fill=(254, 240, 138, 255))
        elif show_item_names and (det.grid_w >= 2 or tier in ("divine", "high")):
            short_name = det.entry.name if len(det.entry.name) <= 17 else det.entry.name[:16] + "…"
            nb = draw.textbbox((0, 0), short_name, font=f_name)
            nw = nb[2] - nb[0] + 8
            nh = nb[3] - nb[1] + 5
            nx = int(det.screen_x + (det.screen_w - nw) / 2)
            ny = det.screen_y + 2
            draw.rounded_rectangle([nx, ny, nx + nw, ny + nh], radius=3, fill=(9, 13, 22, 220))
            draw.text((nx + 4, ny + 2), short_name, font=f_name, fill=(229, 231, 235, 255))

    if hover_result is not None:
        _, border_rgba, text_rgba = TIER_PALETTE_RGBA.get(hover_result.tier, TIER_PALETTE_RGBA["low"])
        title = hover_result.item.display_name
        notes = " · ".join(hover_result.notes) if hover_result.notes else hover_result.source
        tb1 = draw.textbbox((0, 0), title, font=f_header)
        tb2 = draw.textbbox((0, 0), hover_result.price_label, font=f_price_lg)
        tb3 = draw.textbbox((0, 0), notes, font=f_name)
        cw = max(tb1[2] - tb1[0], tb2[2] - tb2[0], tb3[2] - tb3[0], 190) + 28
        ch = 78
        cx = min(max(10, hover_result.screen_x + 14), base.width - cw - 10)
        cy = max(10, hover_result.screen_y - ch - 12)
        draw.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=8, fill=(11, 15, 25, 240), outline=border_rgba, width=2)
        draw.text((cx + 12, cy + 8), title, font=f_header, fill=(250, 204, 21, 255))
        draw.text((cx + 12, cy + 30), hover_result.price_label, font=f_price_lg, fill=text_rgba)
        draw.text((cx + 12, cy + 54), notes, font=f_name, fill=(203, 213, 225, 255))

    composited = Image.alpha_composite(base, overlay).convert("RGB")
    return cv2.cvtColor(np.array(composited), cv2.COLOR_RGB2BGR)
