"""Transparent click-through always-on-top PyQt6 overlay window for PoE 2 v2."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import sys
import time
from typing import Iterator, Optional

from PyQt6.QtCore import QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from ..models import ClipboardPriceResult, DetectedItem, ScanZone, format_price

# Tier color palettes: (bg_hex, border_hex, text_hex, highlight_frame_alpha)
TIER_COLORS: dict[str, tuple[str, str, str, int]] = {
    "divine": ("#7F1D1D", "#FBBF24", "#FEF08A", 230),
    "high": ("#78350F", "#F59E0B", "#FEF3C7", 180),
    "mid": ("#1E293B", "#EAB308", "#FDE047", 120),
    "low": ("#0F172A", "#64748B", "#E2E8F0", 0),
}

RARITY_COLORS: dict[str, str] = {
    "Unique": "#E07A38",
    "Rare": "#FACC15",
    "Magic": "#7DA6FF",
    "Currency": "#C8B896",
    "Gem": "#2DD4BF",
    "Normal": "#E5E7EB",
}


def _apply_windows_click_through(hwnd: int) -> None:
    """Make window click-through and non-activating on Windows (visible in user screenshots)."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        WDA_NONE = 0x00000000
        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        new_style = ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
        # Keep overlay visible in user screenshots / OBS / Discord by default
        user32.SetWindowDisplayAffinity(hwnd, WDA_NONE)
    except Exception:
        pass


def _set_windows_exclude_from_capture(hwnd: int, exclude: bool) -> None:
    """Temporarily toggle WDA_EXCLUDEFROMCAPTURE only during our own internal mss capture."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        WDA_NONE = 0x00000000
        WDA_EXCLUDEFROMCAPTURE = 0x00000011
        ctypes.windll.user32.SetWindowDisplayAffinity(
            hwnd,
            WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE,
        )
        if exclude:
            try:
                ctypes.windll.dwmapi.DwmFlush()
            except Exception:
                time.sleep(0.016)
    except Exception:
        pass


class PriceOverlayWindow(QWidget):
    """Fullscreen transparent click-through overlay that draws item prices on top of PoE 2."""

    def __init__(
        self,
        display_unit: str = "auto",
        show_item_names: bool = True,
        show_zone_totals: bool = True,
        badge_opacity: float = 0.92,
    ) -> None:
        super().__init__(None)
        self.display_unit = display_unit
        self.show_item_names = show_item_names
        self.show_zone_totals = show_zone_totals
        self.badge_opacity = badge_opacity

        self._zones: list[ScanZone] = []
        self._detections: list[DetectedItem] = []
        self._hover_result: Optional[ClipboardPriceResult] = None
        self._status_toast: str = ""
        self._jackpot_banner: str = ""
        self._visible_badges: bool = False

        self.setWindowTitle("PoE2 Price Overlay Layer")
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._sync_screen_geometry()

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        self._jackpot_timer = QTimer(self)
        self._jackpot_timer.setSingleShot(True)
        self._jackpot_timer.timeout.connect(self._clear_jackpot)

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self.clear_hover_result)

    def _sync_screen_geometry(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())
        else:
            self.setGeometry(0, 0, 1920, 1080)

    def _dpr(self) -> float:
        dpr = float(self.devicePixelRatioF())
        return dpr if dpr > 0.1 else 1.0

    def _to_logical(self, px: float) -> int:
        return int(round(px / self._dpr()))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _apply_windows_click_through(int(self.winId()))

    @contextmanager
    def excluded_from_capture(self) -> Iterator[None]:
        """Hide overlay from mss ONLY during the ~15ms internal scan capture, then keep it visible for user screenshots."""
        if not self.isVisible():
            yield
            return
        if sys.platform == "win32":
            hwnd = int(self.winId())
            _set_windows_exclude_from_capture(hwnd, True)
            try:
                yield
            finally:
                _set_windows_exclude_from_capture(hwnd, False)
        else:
            self.hide()
            QApplication.processEvents()
            try:
                yield
            finally:
                self.show()

    def update_settings(
        self,
        display_unit: str,
        show_item_names: bool,
        show_zone_totals: bool,
        badge_opacity: float,
    ) -> None:
        self.display_unit = display_unit
        self.show_item_names = show_item_names
        self.show_zone_totals = show_zone_totals
        self.badge_opacity = badge_opacity
        self.update()

    def set_scan_results(self, zones: list[ScanZone], detections: list[DetectedItem]) -> None:
        self._sync_screen_geometry()
        self._zones = list(zones)
        self._detections = list(detections)
        self._visible_badges = True
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()

    def set_hover_result(self, result: ClipboardPriceResult, auto_hide_ms: int = 9000) -> None:
        self._sync_screen_geometry()
        self._hover_result = result
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        if auto_hide_ms > 0:
            self._hover_timer.start(auto_hide_ms)

    def show_toast(self, message: str, duration_ms: int = 2600) -> None:
        self._sync_screen_geometry()
        self._status_toast = message
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        self._toast_timer.start(duration_ms)

    def show_jackpot_banner(self, message: str, duration_ms: int = 5500) -> None:
        self._sync_screen_geometry()
        self._jackpot_banner = message
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        self._jackpot_timer.start(duration_ms)

    def _clear_toast(self) -> None:
        self._status_toast = ""
        self.update()

    def _clear_jackpot(self) -> None:
        self._jackpot_banner = ""
        self.update()

    def clear_hover_result(self) -> None:
        self._hover_result = None
        self.update()

    def clear_scan_results(self) -> None:
        self._zones = []
        self._detections = []
        self._visible_badges = False
        self.update()

    def clear_all(self) -> None:
        self._zones = []
        self._detections = []
        self._hover_result = None
        self._jackpot_banner = ""
        self._visible_badges = False
        self.update()

    @property
    def has_scan_results(self) -> bool:
        return self._visible_badges and (bool(self._detections) or bool(self._zones))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        if self._visible_badges:
            if self.show_zone_totals:
                self._draw_zone_headers(painter)
            for det in self._detections:
                self._draw_item_badge(painter, det)

        if self._hover_result is not None:
            self._draw_hover_card(painter, self._hover_result)

        if self._jackpot_banner:
            self._draw_jackpot_banner(painter, self._jackpot_banner)
        elif self._status_toast:
            self._draw_toast(painter, self._status_toast)

        painter.end()

    def _draw_zone_headers(self, painter: QPainter) -> None:
        by_zone: dict[str, list[DetectedItem]] = {}
        for d in self._detections:
            by_zone.setdefault(d.zone_name, []).append(d)

        font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetrics(font)

        for zone in self._zones:
            items = by_zone.get(zone.name, [])
            tot_ex = sum(i.total_exalted for i in items)
            tot_div = sum(i.total_divine for i in items)
            tot_lbl, _ = format_price(tot_ex, tot_div, display_unit=self.display_unit) if items else ("0 ex", "low")
            text = f" {zone.name} · {len(items)} ítems · Total: {tot_lbl} "
            tw = fm.horizontalAdvance(text) + 16
            th = fm.height() + 8
            rx = self._to_logical(zone.x) - self.x()
            ry = max(6, self._to_logical(zone.y) - self.y() - th - 6)

            bg = QColor("#0B0F19")
            bg.setAlpha(int(232 * self.badge_opacity))
            border = QColor("#C9A25B")
            border.setAlpha(225)

            path = QPainterPath()
            path.addRoundedRect(QRectF(rx, ry, tw, th), 5.0, 5.0)
            painter.fillPath(path, bg)
            painter.setPen(QPen(border, 1.3))
            painter.drawPath(path)

            painter.setPen(QColor("#F3E8C8"))
            painter.drawText(QRect(rx, ry, tw, th), Qt.AlignmentFlag.AlignCenter, text)

    def _draw_item_badge(self, painter: QPainter, det: DetectedItem) -> None:
        price_text, tier = format_price(det.total_exalted, det.total_divine, display_unit=self.display_unit)
        bg_hex, border_hex, text_hex, frame_alpha = TIER_COLORS.get(tier, TIER_COLORS["low"])

        sx = self._to_logical(det.screen_x) - self.x()
        sy = self._to_logical(det.screen_y) - self.y()
        sw = max(14, self._to_logical(det.screen_w))
        sh = max(14, self._to_logical(det.screen_h))

        if det.is_best_pick:
            frame_alpha = max(frame_alpha, 215)
            border_hex = "#FBBF24"

        if frame_alpha > 0:
            frame_color = QColor(border_hex)
            frame_color.setAlpha(frame_alpha)
            pen_w = 2.6 if (tier == "divine" or det.is_best_pick) else (1.8 if tier == "high" else 1.2)
            painter.setPen(QPen(frame_color, pen_w))
            painter.drawRoundedRect(
                QRectF(sx + 1.5, sy + 1.5, sw - 3, sh - 3),
                4.0,
                4.0,
            )

        compact = sw < 34
        price_font = QFont("Segoe UI", 7 if compact else (9 if det.grid_w >= 2 else 8), QFont.Weight.Bold)
        painter.setFont(price_font)
        fm = QFontMetrics(price_font)

        pill_text = price_text if (det.stack_size <= 1 or compact) else f"{price_text} ×{det.stack_size}"
        if det.entry.category.startswith("Unique") and not compact and not pill_text.endswith("+"):
            pill_text = f"{pill_text}+"
        pw = min(max(fm.horizontalAdvance(pill_text) + 10, 30 if compact else 38), max(sw + 22, 74))
        ph = fm.height() + 4
        px = int(sx + (sw - pw) / 2)
        py = int(sy + sh - ph - 2)

        bg = QColor(bg_hex)
        bg.setAlpha(int(242 * self.badge_opacity))
        border = QColor(border_hex)
        border.setAlpha(245)

        path = QPainterPath()
        path.addRoundedRect(QRectF(px, py, pw, ph), 4.0, 4.0)
        painter.fillPath(path, bg)
        painter.setPen(QPen(border, 1.5 if (tier in ("divine", "high") or det.is_best_pick) else 1.0))
        painter.drawPath(path)

        painter.setPen(QColor(text_hex))
        painter.drawText(QRect(px, py, pw, ph), Qt.AlignmentFlag.AlignCenter, pill_text)

        # Best pick / item name micro-tag at top
        if det.is_best_pick and not compact:
            tag_font = QFont("Segoe UI", 7, QFont.Weight.Bold)
            painter.setFont(tag_font)
            tfm = QFontMetrics(tag_font)
            tag_txt = "★ TOP"
            tw = tfm.horizontalAdvance(tag_txt) + 8
            th = tfm.height() + 2
            tx = int(sx + (sw - tw) / 2)
            ty = max(2, sy - th // 2)
            tpath = QPainterPath()
            tpath.addRoundedRect(QRectF(tx, ty, tw, th), 3.0, 3.0)
            painter.fillPath(tpath, QColor(127, 29, 29, 238))
            painter.setPen(QPen(QColor("#FBBF24"), 1.0))
            painter.drawPath(tpath)
            painter.setPen(QColor("#FEF08A"))
            painter.drawText(QRect(tx, ty, tw, th), Qt.AlignmentFlag.AlignCenter, tag_txt)
        elif self.show_item_names and not compact and (det.grid_w >= 2 or tier in ("divine", "high")):
            name_font = QFont("Segoe UI", 7, QFont.Weight.DemiBold)
            painter.setFont(name_font)
            nfm = QFontMetrics(name_font)
            max_w = max(sw + 14, 72)
            elided = nfm.elidedText(det.entry.name, Qt.TextElideMode.ElideRight, max_w - 8)
            nw = nfm.horizontalAdvance(elided) + 8
            nh = nfm.height() + 3
            nx = int(sx + (sw - nw) / 2)
            ny = sy + 2

            nbg = QColor("#090D16")
            nbg.setAlpha(int(215 * self.badge_opacity))
            npath = QPainterPath()
            npath.addRoundedRect(QRectF(nx, ny, nw, nh), 3.0, 3.0)
            painter.fillPath(npath, nbg)
            painter.setPen(QColor("#E5E7EB"))
            painter.drawText(QRect(nx, ny, nw, nh), Qt.AlignmentFlag.AlignCenter, elided)

    def _draw_hover_card(self, painter: QPainter, res: ClipboardPriceResult) -> None:
        _, border_hex, text_hex, _ = TIER_COLORS.get(res.tier, TIER_COLORS["low"])
        if res.is_loading:
            border_hex = "#C9A25B"
            text_hex = "#FDE68A"
        title_color = QColor(RARITY_COLORS.get(res.item.rarity, "#E5E7EB"))

        title_font = QFont("Segoe UI", 10, QFont.Weight.Bold)
        price_font = QFont("Segoe UI", 13, QFont.Weight.ExtraBold)
        filter_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
        note_font = QFont("Segoe UI", 8)

        tfm = QFontMetrics(title_font)
        pfm = QFontMetrics(price_font)
        ffm = QFontMetrics(filter_font)
        nfm = QFontMetrics(note_font)

        title = res.item.display_name
        filter_line = "Filtros: " + " · ".join(res.filter_tags) if res.filter_tags else ""
        notes_line = " · ".join(res.notes) if res.notes else f"{res.item.rarity} · {res.source}"
        if res.base_floor_label and res.source == "PoE 2 Trade Oficial":
            footer_line = f"{res.source} · Base ninja: {res.base_floor_label} · ESC cerrar"
        else:
            footer_line = f"{res.source}  ·  ESC para cerrar"

        w = max(
            tfm.horizontalAdvance(title) + 26,
            pfm.horizontalAdvance(res.price_label) + 26,
            ffm.horizontalAdvance(filter_line) + 26 if filter_line else 0,
            nfm.horizontalAdvance(notes_line) + 26,
            nfm.horizontalAdvance(footer_line) + 26,
            245,
        )
        w = min(w, 460)
        extra_filter_h = (ffm.height() + 4) if filter_line else 0
        h = tfm.height() + pfm.height() + extra_filter_h + nfm.height() * 2 + 32

        lx = self._to_logical(res.screen_x) - self.x()
        ly = self._to_logical(res.screen_y) - self.y()
        gx = min(max(12, lx + 18), self.width() - w - 12)
        gy = ly - h - 14
        if gy < 12:
            gy = min(self.height() - h - 12, ly + 24)

        card_bg = QColor("#0B0F19")
        card_bg.setAlpha(int(246 * self.badge_opacity))
        border_col = QColor(border_hex)

        path = QPainterPath()
        path.addRoundedRect(QRectF(gx, gy, w, h), 8.0, 8.0)
        painter.fillPath(path, card_bg)
        painter.setPen(QPen(border_col, 1.8))
        painter.drawPath(path)

        y = gy + 8
        painter.setFont(title_font)
        painter.setPen(title_color)
        painter.drawText(
            QRect(gx + 12, y, w - 24, tfm.height()),
            Qt.AlignmentFlag.AlignLeft,
            tfm.elidedText(title, Qt.TextElideMode.ElideRight, w - 24),
        )
        y += tfm.height() + 4

        painter.setFont(price_font)
        painter.setPen(QColor(text_hex))
        painter.drawText(QRect(gx + 12, y, w - 24, pfm.height()), Qt.AlignmentFlag.AlignLeft, res.price_label)
        y += pfm.height() + 4

        if filter_line:
            painter.setFont(filter_font)
            painter.setPen(QColor("#FBBF24"))
            painter.drawText(
                QRect(gx + 12, y, w - 24, ffm.height()),
                Qt.AlignmentFlag.AlignLeft,
                ffm.elidedText(filter_line, Qt.TextElideMode.ElideRight, w - 24),
            )
            y += ffm.height() + 4

        painter.setFont(note_font)
        painter.setPen(QColor("#CBD5E1"))
        painter.drawText(
            QRect(gx + 12, y, w - 24, nfm.height()),
            Qt.AlignmentFlag.AlignLeft,
            nfm.elidedText(notes_line, Qt.TextElideMode.ElideRight, w - 24),
        )
        y += nfm.height() + 3

        painter.setPen(QColor("#94A3B8"))
        painter.drawText(
            QRect(gx + 12, y, w - 24, nfm.height()),
            Qt.AlignmentFlag.AlignLeft,
            nfm.elidedText(footer_line, Qt.TextElideMode.ElideRight, w - 24),
        )

    def _draw_jackpot_banner(self, painter: QPainter, text: str) -> None:
        font = QFont("Segoe UI", 12, QFont.Weight.ExtraBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(text) + 38
        th = fm.height() + 18
        tx = int((self.width() - tw) / 2)
        ty = 22

        bg = QColor("#7F1D1D")
        bg.setAlpha(242)
        path = QPainterPath()
        path.addRoundedRect(QRectF(tx, ty, tw, th), 9.0, 9.0)
        painter.fillPath(path, bg)
        painter.setPen(QPen(QColor("#FBBF24"), 2.4))
        painter.drawPath(path)
        painter.setPen(QColor("#FEF08A"))
        painter.drawText(QRect(tx, ty, tw, th), Qt.AlignmentFlag.AlignCenter, text)

    def _draw_toast(self, painter: QPainter, text: str) -> None:
        font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(text) + 28
        th = fm.height() + 14
        tx = int((self.width() - tw) / 2)
        ty = 26

        bg = QColor("#0B0F19")
        bg.setAlpha(235)
        path = QPainterPath()
        path.addRoundedRect(QRectF(tx, ty, tw, th), 7.0, 7.0)
        painter.fillPath(path, bg)
        painter.setPen(QPen(QColor("#C9A25B"), 1.3))
        painter.drawPath(path)
        painter.setPen(QColor("#F8FAFC"))
        painter.drawText(QRect(tx, ty, tw, th), Qt.AlignmentFlag.AlignCenter, text)
