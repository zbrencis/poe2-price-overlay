"""Transparent click-through always-on-top PyQt6 overlay window with official PoE 2 currency icons."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import sys
import time
from typing import Iterator, Optional

from PyQt6.QtCore import QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from ..models import ClipboardPriceResult, DetectedItem, ScanZone, format_price_parts
from .currency_icons import CurrencyIconCache

# Tier palettes: (bg_top, bg_bottom, border_hex, text_hex, highlight_frame_alpha)
TIER_COLORS: dict[str, tuple[str, str, str, str, int]] = {
    "mirror": ("#6B21A8", "#2E1065", "#E879F9", "#FFFFFF", 250),
    "divine": ("#991B1B", "#450A0A", "#FBBF24", "#FEF08A", 245),
    "high": ("#B45309", "#451A03", "#FBBF24", "#FEF3C7", 215),
    "mid": ("#1E3A5F", "#0F172A", "#FACC15", "#FEF08A", 170),
    "low": ("#1A2438", "#0A0E18", "#94A3B8", "#FFFFFF", 85),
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
    """Fullscreen transparent click-through overlay that draws item prices + currency icons on top of PoE 2."""

    def __init__(
        self,
        display_unit: str = "auto",
        show_item_names: bool = True,
        show_zone_totals: bool = True,
        badge_opacity: float = 0.96,
        badge_scale: float = 1.22,
        icon_cache: Optional[CurrencyIconCache] = None,
    ) -> None:
        super().__init__(None)
        self.display_unit = display_unit
        self.show_item_names = show_item_names
        self.show_zone_totals = show_zone_totals
        self.badge_opacity = badge_opacity
        self.badge_scale = max(0.85, min(1.65, float(badge_scale)))
        self.icon_cache = icon_cache or CurrencyIconCache()
        self.divine_per_mirror: float = 1500.0

        self._zones: list[ScanZone] = []
        self._detections: list[DetectedItem] = []
        self._reroll_guard_item: Optional[DetectedItem] = None
        self._defer_pending: list = []
        self._defer_returned: list = []
        self._filter_label: str = ""
        self._hidden_count: int = 0
        self._ritual_header_bottom_y: int = 0
        self._pulse_phase: int = 0
        self._hover_result: Optional[ClipboardPriceResult] = None
        self._status_toast: str = ""
        self._jackpot_banner: str = ""
        self._jackpot_currency: str = "divine"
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

        self._pulse_timer = QTimer(self)
        self._pulse_timer.timeout.connect(self._on_pulse_tick)

    @staticmethod
    def _non_fullscreen_rect(geo: QRect) -> QRect:
        """Subtract 1px from bottom so Windows Explorer never classifies the overlay as fullscreen and hides the taskbar."""
        return QRect(geo.x(), geo.y(), geo.width(), max(100, geo.height() - 1))

    def _sync_screen_geometry(self) -> None:
        if getattr(self, "_target_screen_geo", None) is not None:
            self.setGeometry(self._non_fullscreen_rect(self._target_screen_geo))
            return
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(self._non_fullscreen_rect(screen.geometry()))
        else:
            self.setGeometry(0, 0, 1920, 1079)

    def sync_to_screen_rect(self, phys_x: int, phys_y: int, phys_w: int, phys_h: int) -> None:
        """Align overlay window to the monitor matching physical capture rectangle (multi-monitor support)."""
        cx = phys_x + phys_w // 2
        cy = phys_y + phys_h // 2
        chosen = None
        for scr in QApplication.screens():
            g = scr.geometry()
            dpr = float(scr.devicePixelRatio()) or 1.0
            gx0 = int(round(g.x() * dpr))
            gy0 = int(round(g.y() * dpr))
            gx1 = gx0 + int(round(g.width() * dpr))
            gy1 = gy0 + int(round(g.height() * dpr))
            if gx0 <= cx < gx1 and gy0 <= cy < gy1:
                chosen = g
                break
        if chosen is None:
            scr = QApplication.primaryScreen()
            chosen = scr.geometry() if scr is not None else QRect(0, 0, 1920, 1080)
        self._target_screen_geo = chosen
        target = self._non_fullscreen_rect(chosen)
        if self.geometry() != target:
            self.setGeometry(target)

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

    def set_divine_per_mirror(self, rate: float) -> None:
        if rate >= 50.0:
            self.divine_per_mirror = float(rate)

    def update_settings(
        self,
        display_unit: str,
        show_item_names: bool,
        show_zone_totals: bool,
        badge_opacity: float,
        badge_scale: float = 1.22,
    ) -> None:
        self.display_unit = display_unit
        self.show_item_names = show_item_names
        self.show_zone_totals = show_zone_totals
        self.badge_opacity = badge_opacity
        self.badge_scale = max(0.85, min(1.65, float(badge_scale)))
        self.update()

    def set_scan_results(
        self,
        zones: list[ScanZone],
        detections: list[DetectedItem],
        reroll_guard_item: Optional[DetectedItem] = None,
        defer_pending: Optional[list] = None,
        defer_returned: Optional[list] = None,
        filter_label: str = "",
        hidden_count: int = 0,
    ) -> None:
        self._sync_screen_geometry()
        self._zones = list(zones)
        self._detections = list(detections)
        self._reroll_guard_item = reroll_guard_item
        self._defer_pending = list(defer_pending) if defer_pending else []
        self._defer_returned = list(defer_returned) if defer_returned else []
        self._filter_label = filter_label
        self._hidden_count = max(0, int(hidden_count))
        self._visible_badges = True
        self._status_toast = ""
        self._toast_timer.stop()
        if self._reroll_guard_item is not None:
            if not self._pulse_timer.isActive():
                self._pulse_phase = 0
                self._pulse_timer.start(340)
        else:
            self._pulse_timer.stop()
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()

    def _on_pulse_tick(self) -> None:
        if not self._visible_badges or self._reroll_guard_item is None:
            self._pulse_timer.stop()
            return
        self._pulse_phase = (self._pulse_phase + 1) % 2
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

    def show_jackpot_banner(self, message: str, duration_ms: int = 5500, currency_key: str = "divine") -> None:
        self._sync_screen_geometry()
        self._jackpot_banner = message
        self._jackpot_currency = currency_key
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        self._jackpot_timer.start(duration_ms)

    def _hide_if_empty(self) -> None:
        """Hide the transparent overlay window completely when nothing is drawn so it never interferes with desktop/taskbar."""
        has_anything = (
            self._visible_badges
            or (self._hover_result is not None)
            or bool(self._jackpot_banner)
            or bool(self._status_toast)
        )
        if not has_anything and self.isVisible():
            self.hide()

    def _clear_toast(self) -> None:
        self._status_toast = ""
        self.update()
        self._hide_if_empty()

    def _clear_jackpot(self) -> None:
        self._jackpot_banner = ""
        self.update()
        self._hide_if_empty()

    def clear_hover_result(self) -> None:
        self._hover_result = None
        self.update()
        self._hide_if_empty()

    def clear_scan_results(self) -> None:
        self._zones = []
        self._detections = []
        self._reroll_guard_item = None
        self._defer_pending = []
        self._defer_returned = []
        self._filter_label = ""
        self._hidden_count = 0
        self._visible_badges = False
        self._pulse_timer.stop()
        self.update()
        self._hide_if_empty()

    def clear_all(self) -> None:
        self._zones = []
        self._detections = []
        self._reroll_guard_item = None
        self._defer_pending = []
        self._defer_returned = []
        self._filter_label = ""
        self._hidden_count = 0
        self._hover_result = None
        self._jackpot_banner = ""
        self._status_toast = ""
        self._visible_badges = False
        self._pulse_timer.stop()
        self.update()
        self._hide_if_empty()

    @property
    def has_scan_results(self) -> bool:
        return self._visible_badges and (bool(self._detections) or bool(self._zones))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        if self._visible_badges:
            self._ritual_header_bottom_y = 0
            if self.show_zone_totals:
                self._draw_zone_headers(painter)
            self._draw_defer_reminder(painter)
            for det in self._detections:
                self._draw_item_badge(painter, det)
            if self._reroll_guard_item is not None:
                self._draw_reroll_guard(painter)

        if self._hover_result is not None:
            self._draw_hover_card(painter, self._hover_result)

        if self._jackpot_banner:
            self._draw_jackpot_banner(painter, self._jackpot_banner, self._jackpot_currency)
        elif self._status_toast:
            self._draw_toast(painter, self._status_toast)

        painter.end()

    def _fill_gradient_pill(
        self,
        painter: QPainter,
        rect: QRectF,
        radius: float,
        top_hex: str,
        bot_hex: str,
        border_hex: str,
        border_w: float,
        alpha: int,
    ) -> None:
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        c_top = QColor(top_hex)
        c_top.setAlpha(alpha)
        c_bot = QColor(bot_hex)
        c_bot.setAlpha(alpha)
        grad.setColorAt(0.0, c_top)
        grad.setColorAt(1.0, c_bot)

        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.fillPath(path, grad)
        bcol = QColor(border_hex)
        bcol.setAlpha(min(255, alpha + 20))
        painter.setPen(QPen(bcol, border_w))
        painter.drawPath(path)

    @staticmethod
    def _draw_shadowed_text(
        painter: QPainter,
        rect: QRect,
        align: Qt.AlignmentFlag,
        text: str,
        color_hex: str,
    ) -> None:
        painter.setPen(QColor(0, 0, 0, 230))
        painter.drawText(rect.translated(1, 1), align, text)
        painter.setPen(QColor(color_hex))
        painter.drawText(rect, align, text)

    def _ritual_zone(self) -> Optional[ScanZone]:
        for z in self._zones:
            if z.zone_type == "ritual":
                return z
        return None

    def _draw_zone_headers(self, painter: QPainter) -> None:
        by_zone: dict[str, list[DetectedItem]] = {}
        for d in self._detections:
            by_zone.setdefault(d.zone_name, []).append(d)

        hdr_pt = max(9, int(round(9.2 * self.badge_scale)))
        font = QFont("Segoe UI", hdr_pt, QFont.Weight.ExtraBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        icon_sz = max(15, int(round(16 * self.badge_scale)))

        for zone in self._zones:
            items = by_zone.get(zone.name, [])
            tot_ex = sum(i.total_exalted for i in items)
            tot_div = sum(i.total_divine for i in items)
            amt_str, cur_key, _ = (
                format_price_parts(tot_ex, tot_div, self.display_unit, self.divine_per_mirror, round_whole=True)
                if items
                else ("0", "exalted", "low")
            )
            if zone.zone_type == "ritual":
                shown_n = len(items)
                total_n = shown_n + max(0, self._hidden_count)
                cnt_txt = f"{shown_n}/{total_n} ítems" if self._hidden_count > 0 else f"{shown_n} ítems"
                flt_txt = f" · {self._filter_label}" if self._filter_label else ""
                prefix = f"Ritual · {cnt_txt}{flt_txt} · Total: {amt_str}"
            else:
                prefix = f"{zone.name} · {len(items)} ítems · Total: {amt_str}"

            tw = fm.horizontalAdvance(prefix) + icon_sz + 26
            th = max(fm.height(), icon_sz) + 8
            zx = self._to_logical(zone.x) - self.x()
            zy = self._to_logical(zone.y) - self.y()
            zw = self._to_logical(zone.width)
            zh = self._to_logical(zone.height)

            if zone.zone_type == "ritual":
                # Dock cleanly inside the empty dark wooden tray directly beneath the Ritual grid
                rx = int(zx + (zw - tw) / 2)
                ry = int(zy + zh + max(8, int(zh * 0.022)))
                self._ritual_header_bottom_y = ry + th
            elif zone.zone_type == "expedition":
                # Dock cleanly centered beneath the parchment book so it never covers 'Runeshape Combinations'
                rx = int(zx + (zw - tw) / 2)
                ry = int(zy + zh + 10)
            else:
                rx = zx
                ry = max(6, zy - th - 6)

            self._fill_gradient_pill(
                painter,
                QRectF(rx, ry, tw, th),
                6.0,
                "#1C263E",
                "#0B101C",
                "#EAB308",
                1.6,
                int(248 * self.badge_opacity),
            )

            text_w = fm.horizontalAdvance(prefix)
            tx = rx + 11
            self._draw_shadowed_text(
                painter,
                QRect(tx, ry, text_w + 4, th),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                prefix,
                "#FEF3C7",
            )

            orb = self.icon_cache.get_pixmap(cur_key, icon_sz)
            painter.drawPixmap(tx + text_w + 6, ry + (th - icon_sz) // 2, orb)

    def _draw_defer_reminder(self, painter: QPainter) -> None:
        rz = self._ritual_zone()
        if rz is None or (not self._defer_returned and not self._defer_pending):
            return

        zx = self._to_logical(rz.x) - self.x()
        zy = self._to_logical(rz.y) - self.y()
        zw = self._to_logical(rz.width)
        zh = self._to_logical(rz.height)

        pt = max(8, int(round(8.5 * self.badge_scale)))
        font = QFont("Segoe UI", pt, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        icon_sz = max(14, int(round(15 * self.badge_scale)))

        if self._defer_returned:
            item = self._defer_returned[0]
            amt, cur_key, _ = format_price_parts(
                item.exalted_value, item.divine_value, self.display_unit, self.divine_per_mirror, round_whole=True
            )
            extra = f" (+{len(self._defer_returned) - 1})" if len(self._defer_returned) > 1 else ""
            txt = f"✓ ¡DEFER EN ALTAR! {item.name}{extra} · {amt}"
            bg_top, bg_bot, border_hex, text_hex = ("#065F46", "#022C22", "#34D399", "#ECFDF5")
        else:
            item = self._defer_pending[0]
            amt, cur_key, _ = format_price_parts(
                item.exalted_value, item.divine_value, self.display_unit, self.divine_per_mirror, round_whole=True
            )
            extra = f" (+{len(self._defer_pending) - 1} más)" if len(self._defer_pending) > 1 else ""
            txt = f"⏳ Defer pendientes: {item.name} · {amt}"
            bg_top, bg_bot, border_hex, text_hex = ("#292524", "#0C0A09", "#F59E0B", "#FDE68A")
            if extra:
                txt_suffix = extra
            else:
                txt_suffix = ""

        if self._defer_returned:
            txt_suffix = ""

        tw_main = fm.horizontalAdvance(txt)
        tw_suf = fm.horizontalAdvance(txt_suffix) if txt_suffix else 0
        tw = tw_main + icon_sz + tw_suf + 28
        th = max(fm.height(), icon_sz) + 6
        rx = int(zx + (zw - tw) / 2)
        base_y = self._ritual_header_bottom_y + 4 if self._ritual_header_bottom_y > 0 else int(zy + zh + int(zh * 0.085))
        ry = base_y

        self._fill_gradient_pill(
            painter,
            QRectF(rx, ry, tw, th),
            5.5,
            bg_top,
            bg_bot,
            border_hex,
            1.6,
            int(246 * self.badge_opacity),
        )
        tx = rx + 11
        self._draw_shadowed_text(
            painter,
            QRect(tx, ry, tw_main + 4, th),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            txt,
            text_hex,
        )
        orb = self.icon_cache.get_pixmap(cur_key, icon_sz)
        orb_x = tx + tw_main + 5
        painter.drawPixmap(orb_x, ry + (th - icon_sz) // 2, orb)
        if txt_suffix:
            self._draw_shadowed_text(
                painter,
                QRect(orb_x + icon_sz + 4, ry, tw_suf + 4, th),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                txt_suffix,
                "#CBD5E1",
            )

    def _draw_reroll_guard(self, painter: QPainter) -> None:
        """Draw pulsing anti-Reroll warning directly over the Reroll dice button + Defer highlight when a jackpot is present."""
        item = self._reroll_guard_item
        rz = self._ritual_zone()
        if item is None or rz is None:
            return

        zx = self._to_logical(rz.x) - self.x()
        zy = self._to_logical(rz.y) - self.y()
        zw = self._to_logical(rz.width)
        zh = self._to_logical(rz.height)

        pulse_bright = (self._pulse_phase % 2) == 0

        # 1. Exact Reroll dice button rectangle (measured on 16:9 PoE 2 Ritual UI)
        rr_x = zx + zw * 0.078
        rr_y = zy - zh * 0.155
        rr_w = zw * 0.108
        rr_h = zh * 0.140
        rr_rect = QRectF(rr_x, rr_y, rr_w, rr_h)

        # Translucent crimson warning overlay + pulsing thick frame + diagonal caution slash
        fill_col = QColor("#DC2626")
        fill_col.setAlpha(105 if pulse_bright else 55)
        path = QPainterPath()
        path.addRoundedRect(rr_rect, 6.0, 6.0)
        painter.fillPath(path, fill_col)

        glow_col = QColor("#EF4444" if pulse_bright else "#FBBF24")
        glow_col.setAlpha(165 if pulse_bright else 110)
        painter.setPen(QPen(glow_col, 6.0))
        painter.drawRoundedRect(rr_rect, 6.0, 6.0)

        border_col = QColor("#FEF08A" if pulse_bright else "#EF4444")
        painter.setPen(QPen(border_col, 2.6))
        painter.drawRoundedRect(rr_rect, 6.0, 6.0)

        # Bold micro-badge right across the bottom of the Reroll button
        tag_font = QFont("Segoe UI", max(8, int(round(8.2 * self.badge_scale))), QFont.Weight.ExtraBold)
        painter.setFont(tag_font)
        tfm = QFontMetrics(tag_font)
        no_txt = "⚠ NO REROLL"
        nw = tfm.horizontalAdvance(no_txt) + 12
        nh = tfm.height() + 4
        nx = int(rr_x + (rr_w - nw) / 2)
        ny = int(rr_y + rr_h - nh + 4)
        self._fill_gradient_pill(
            painter,
            QRectF(nx, ny, nw, nh),
            4.5,
            "#B91C1C" if pulse_bright else "#7F1D1D",
            "#450A0A",
            "#FBBF24" if pulse_bright else "#F87171",
            1.8,
            252,
        )
        self._draw_shadowed_text(painter, QRect(nx, ny, nw, nh), Qt.AlignmentFlag.AlignCenter, no_txt, "#FEF08A")

        # 2. Highlight the Defer hourglass button on the right as the safe action!
        df_x = zx + zw * 0.820
        df_y = zy - zh * 0.155
        df_w = zw * 0.108
        df_h = zh * 0.140
        df_rect = QRectF(df_x, df_y, df_w, df_h)
        df_glow = QColor("#10B981")
        df_glow.setAlpha(130 if pulse_bright else 75)
        painter.setPen(QPen(df_glow, 4.5))
        painter.drawRoundedRect(df_rect, 6.0, 6.0)
        painter.setPen(QPen(QColor("#34D399"), 2.2))
        painter.drawRoundedRect(df_rect, 6.0, 6.0)

        df_txt = "DEFER ✓"
        dw = tfm.horizontalAdvance(df_txt) + 12
        dx = int(df_x + (df_w - dw) / 2)
        dy = int(df_y + df_h - nh + 4)
        self._fill_gradient_pill(painter, QRectF(dx, dy, dw, nh), 4.5, "#065F46", "#022C22", "#34D399", 1.5, 248)
        self._draw_shadowed_text(painter, QRect(dx, dy, dw, nh), Qt.AlignmentFlag.AlignCenter, df_txt, "#ECFDF5")

        # 3. Compact high-contrast reminder pill neatly docked directly above the Reroll/Tribute row
        amt_str, cur_key, _ = format_price_parts(
            item.total_exalted, item.total_divine, self.display_unit, self.divine_per_mirror, round_whole=True
        )
        warn_font = QFont("Segoe UI", max(9, int(round(9.5 * self.badge_scale))), QFont.Weight.ExtraBold)
        painter.setFont(warn_font)
        wfm = QFontMetrics(warn_font)
        w_icon = max(16, int(round(17 * self.badge_scale)))
        warn_txt = f"⚠ ¡NO REROLL! · {item.entry.name} · {amt_str}"
        ww = wfm.horizontalAdvance(warn_txt) + w_icon + 26
        wh = max(wfm.height(), w_icon) + 8
        wx = int(zx + (zw - ww) / 2)
        wy = max(6, int(zy - zh * 0.255) - wh // 2)
        self._fill_gradient_pill(
            painter,
            QRectF(wx, wy, ww, wh),
            6.5,
            "#991B1B" if pulse_bright else "#7F1D1D",
            "#450A0A",
            "#FBBF24",
            2.0,
            250,
        )
        wtx = wx + 11
        wtxt_w = wfm.horizontalAdvance(warn_txt)
        self._draw_shadowed_text(
            painter,
            QRect(wtx, wy, wtxt_w + 4, wh),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            warn_txt,
            "#FEF08A",
        )
        orb = self.icon_cache.get_pixmap(cur_key, w_icon)
        painter.drawPixmap(wtx + wtxt_w + 6, wy + (wh - w_icon) // 2, orb)

    def _draw_item_badge(self, painter: QPainter, det: DetectedItem) -> None:
        amt_str, cur_key, tier = format_price_parts(
            det.total_exalted,
            det.total_divine,
            display_unit=self.display_unit,
            divine_per_mirror=self.divine_per_mirror,
            round_whole=True,
        )
        bg_top, bg_bot, border_hex, text_hex, frame_alpha = TIER_COLORS.get(tier, TIER_COLORS["low"])

        sx = self._to_logical(det.screen_x) - self.x()
        sy = self._to_logical(det.screen_y) - self.y()
        sw = max(14, self._to_logical(det.screen_w))
        sh = max(14, self._to_logical(det.screen_h))

        # Sleek, full-row-height pill for Expedition ('Runeshape Combinations') — large legible price + orb icon
        if det.zone_name == "Expedition":
            scaled_pt = max(11, int(round(11.8 * self.badge_scale)))
            price_font = QFont("Segoe UI", scaled_pt, QFont.Weight.ExtraBold)
            painter.setFont(price_font)
            fm = QFontMetrics(price_font)
            icon_sz = max(18, int(round(19.5 * self.badge_scale)))
            gap = 5
            text_w = fm.horizontalAdvance(amt_str)
            content_w = text_w + gap + icon_sz
            pw = max(content_w + 20, 72)
            ph = max(sh - 4, fm.height() + 8, icon_sz + 8)
            px = sx
            py = int(sy + (sh - ph) / 2)
            self._fill_gradient_pill(
                painter,
                QRectF(px, py, pw, ph),
                6.5,
                bg_top,
                bg_bot,
                border_hex,
                2.2 if tier in ("mirror", "divine", "high") else 1.6,
                int(250 * self.badge_opacity),
            )
            start_x = px + (pw - content_w) // 2
            self._draw_shadowed_text(
                painter,
                QRect(start_x, py, text_w + 4, ph),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                amt_str,
                text_hex,
            )
            orb = self.icon_cache.get_pixmap(cur_key, icon_sz)
            painter.drawPixmap(start_x + text_w + gap, py + (ph - icon_sz) // 2, orb)
            return

        if frame_alpha > 0:
            if tier in ("mirror", "divine"):
                glow = QColor(border_hex)
                glow.setAlpha(90)
                painter.setPen(QPen(glow, 5.0))
                painter.drawRoundedRect(QRectF(sx + 1.0, sy + 1.0, sw - 2, sh - 2), 5.0, 5.0)
            frame_color = QColor(border_hex)
            frame_color.setAlpha(frame_alpha)
            pen_w = 2.6 if tier in ("mirror", "divine") else (2.0 if tier in ("high", "mid") else 1.2)
            painter.setPen(QPen(frame_color, pen_w))
            painter.drawRoundedRect(QRectF(sx + 1.5, sy + 1.5, sw - 3, sh - 3), 4.0, 4.0)

        compact = sw < 32
        base_pt = 8.0 if compact else (10.5 if det.grid_w >= 2 else 9.5)
        scaled_pt = max(8, int(round(base_pt * self.badge_scale)))
        price_font = QFont("Segoe UI", scaled_pt, QFont.Weight.ExtraBold)
        painter.setFont(price_font)
        fm = QFontMetrics(price_font)

        num_text = f"{amt_str}+" if (det.entry.category.startswith("Unique") and not compact and amt_str != "<1") else amt_str
        base_icon = 13 if compact else (17 if det.grid_w >= 2 else 16)
        icon_sz = max(13, int(round(base_icon * self.badge_scale)))
        gap = 3
        text_w = fm.horizontalAdvance(num_text)
        content_w = text_w + gap + icon_sz

        pw = max(content_w + 12, 36 if compact else 48)
        ph = max(fm.height(), icon_sz) + 6
        px = int(sx + (sw - pw) / 2)
        py = int(sy + sh - ph - 2)

        self._fill_gradient_pill(
            painter,
            QRectF(px, py, pw, ph),
            5.5,
            bg_top,
            bg_bot,
            border_hex,
            2.0 if tier in ("mirror", "divine", "high") else 1.5,
            int(250 * self.badge_opacity),
        )

        # Draw centered: [high-contrast shadowed number] [official currency orb icon]
        start_x = px + (pw - content_w) // 2
        self._draw_shadowed_text(
            painter,
            QRect(start_x, py, text_w + 3, ph),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            num_text,
            text_hex,
        )
        orb = self.icon_cache.get_pixmap(cur_key, icon_sz)
        painter.drawPixmap(start_x + text_w + gap, py + (ph - icon_sz) // 2, orb)

        # Compact stack badge (×20) in top-right when stacked
        if det.stack_size > 1 and not compact:
            st_font = QFont("Segoe UI", max(7, int(round(7.5 * self.badge_scale))), QFont.Weight.ExtraBold)
            painter.setFont(st_font)
            sfm = QFontMetrics(st_font)
            st_txt = f"×{det.stack_size}"
            stw = sfm.horizontalAdvance(st_txt) + 7
            sth = sfm.height() + 2
            stx = sx + sw - stw - 2
            sty = sy + 2
            self._fill_gradient_pill(painter, QRectF(stx, sty, stw, sth), 3.5, "#1E293B", "#090D16", "#CBD5E1", 1.1, 240)
            self._draw_shadowed_text(painter, QRect(stx, sty, stw, sth), Qt.AlignmentFlag.AlignCenter, st_txt, "#FFFFFF")

        # Item name micro-tag at top for multi-cell or high-value items
        if self.show_item_names and not compact and (det.grid_w >= 2 or tier in ("mirror", "divine", "high")):
            name_font = QFont("Segoe UI", max(7, int(round(7.2 * self.badge_scale))), QFont.Weight.Bold)
            painter.setFont(name_font)
            nfm = QFontMetrics(name_font)
            max_w = max(sw + 18, 82)
            elided = nfm.elidedText(det.entry.name, Qt.TextElideMode.ElideRight, max_w - 8)
            nw = nfm.horizontalAdvance(elided) + 10
            nh = nfm.height() + 3
            nx = int(sx + (sw - nw) / 2)
            ny = sy + 2
            self._fill_gradient_pill(painter, QRectF(nx, ny, nw, nh), 3.5, "#182236", "#090D16", "#64748B", 1.0, int(235 * self.badge_opacity))
            self._draw_shadowed_text(painter, QRect(nx, ny, nw, nh), Qt.AlignmentFlag.AlignCenter, elided, "#F8FAFC")

    def _draw_hover_card(self, painter: QPainter, res: ClipboardPriceResult) -> None:
        _, _, border_hex, text_hex, _ = TIER_COLORS.get(res.tier, TIER_COLORS["low"])
        if res.is_loading:
            border_hex = "#C9A25B"
            text_hex = "#FDE68A"
        title_color = QColor(RARITY_COLORS.get(res.item.rarity, "#E5E7EB"))

        title_font = QFont("Segoe UI", 10, QFont.Weight.Bold)
        price_font = QFont("Segoe UI", 14, QFont.Weight.ExtraBold)
        filter_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
        note_font = QFont("Segoe UI", 8)

        tfm = QFontMetrics(title_font)
        pfm = QFontMetrics(price_font)
        ffm = QFontMetrics(filter_font)
        nfm = QFontMetrics(note_font)

        # Determine if we can show a crisp numeric price + real currency orb icon
        show_icon = (not res.is_loading) and (res.exalted_value is not None) and (res.divine_value is not None)
        price_icon_sz = 20
        cur_key = "exalted"
        price_draw_text = res.price_label
        if show_icon:
            amt_str, cur_key, _ = format_price_parts(
                res.exalted_value or 0.0,
                res.divine_value or 0.0,
                display_unit=self.display_unit,
                divine_per_mirror=self.divine_per_mirror,
            )
            suffix = ""
            if "(Trade2)" in res.price_label:
                suffix = "  (Trade2)"
            elif "(base)" in res.price_label:
                suffix = "  (base)"
            prefix = "~" if res.price_label.startswith("~") else ""
            price_draw_text = f"{prefix}{amt_str}"
            price_suffix_text = suffix
        else:
            price_suffix_text = ""

        title = res.item.display_name
        filter_line = "Filtros: " + " · ".join(res.filter_tags) if res.filter_tags else ""
        notes_line = " · ".join(res.notes) if res.notes else f"{res.item.rarity} · {res.source}"
        if res.base_floor_label and res.source == "PoE 2 Trade Oficial":
            footer_line = f"{res.source} · Base ninja: {res.base_floor_label} · ESC cerrar"
        else:
            footer_line = f"{res.source}  ·  ESC para cerrar"

        price_row_w = pfm.horizontalAdvance(price_draw_text) + (price_icon_sz + 8 if show_icon else 0) + nfm.horizontalAdvance(price_suffix_text)
        w = max(
            tfm.horizontalAdvance(title) + 28,
            price_row_w + 28,
            ffm.horizontalAdvance(filter_line) + 28 if filter_line else 0,
            nfm.horizontalAdvance(notes_line) + 28,
            nfm.horizontalAdvance(footer_line) + 28,
            250,
        )
        w = min(w, 460)
        extra_filter_h = (ffm.height() + 4) if filter_line else 0
        h = tfm.height() + max(pfm.height(), price_icon_sz) + extra_filter_h + nfm.height() * 2 + 34

        lx = self._to_logical(res.screen_x) - self.x()
        ly = self._to_logical(res.screen_y) - self.y()
        gx = min(max(12, lx + 18), self.width() - w - 12)
        gy = ly - h - 14
        if gy < 12:
            gy = min(self.height() - h - 12, ly + 24)

        self._fill_gradient_pill(
            painter,
            QRectF(gx, gy, w, h),
            9.0,
            "#121827",
            "#080B13",
            border_hex,
            1.8,
            int(248 * self.badge_opacity),
        )

        # Top rarity accent strip
        accent = QPainterPath()
        accent.addRoundedRect(QRectF(gx + 10, gy + 2, w - 20, 2.5), 1.2, 1.2)
        painter.fillPath(accent, title_color)

        y = gy + 10
        painter.setFont(title_font)
        painter.setPen(title_color)
        painter.drawText(
            QRect(gx + 12, y, w - 24, tfm.height()),
            Qt.AlignmentFlag.AlignLeft,
            tfm.elidedText(title, Qt.TextElideMode.ElideRight, w - 24),
        )
        y += tfm.height() + 4

        row_h = max(pfm.height(), price_icon_sz)
        painter.setFont(price_font)
        painter.setPen(QColor(text_hex))
        pw_txt = pfm.horizontalAdvance(price_draw_text)
        painter.drawText(QRect(gx + 12, y, pw_txt + 4, row_h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, price_draw_text)
        if show_icon:
            orb = self.icon_cache.get_pixmap(cur_key, price_icon_sz)
            painter.drawPixmap(gx + 12 + pw_txt + 6, y + (row_h - price_icon_sz) // 2, orb)
            if price_suffix_text:
                painter.setFont(note_font)
                painter.setPen(QColor("#94A3B8"))
                painter.drawText(
                    QRect(gx + 12 + pw_txt + price_icon_sz + 8, y, w - 30, row_h),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    price_suffix_text,
                )
        y += row_h + 4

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

    def _draw_jackpot_banner(self, painter: QPainter, text: str, currency_key: str = "divine") -> None:
        font = QFont("Segoe UI", 12, QFont.Weight.ExtraBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        icon_sz = 22
        tw = fm.horizontalAdvance(text) + icon_sz + 44
        th = max(fm.height(), icon_sz) + 18
        tx = int((self.width() - tw) / 2)
        ty = 22

        top_c, bot_c, border_c = ("#581C87", "#1E1B4B", "#E879F9") if currency_key == "mirror" else ("#991B1B", "#450A0A", "#FBBF24")
        self._fill_gradient_pill(painter, QRectF(tx, ty, tw, th), 10.0, top_c, bot_c, border_c, 2.4, 246)
        orb = self.icon_cache.get_pixmap(currency_key, icon_sz)
        painter.drawPixmap(tx + 14, ty + (th - icon_sz) // 2, orb)
        painter.setPen(QColor("#FEF08A" if currency_key != "mirror" else "#F5D0FE"))
        painter.drawText(QRect(tx + icon_sz + 22, ty, tw - icon_sz - 30, th), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

    def _draw_toast(self, painter: QPainter, text: str) -> None:
        font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(text) + 30
        th = fm.height() + 14
        tx = int((self.width() - tw) / 2)
        ty = 26

        self._fill_gradient_pill(painter, QRectF(tx, ty, tw, th), 8.0, "#151D30", "#0A0E18", "#C9A25B", 1.3, 240)
        painter.setPen(QColor("#F8FAFC"))
        painter.drawText(QRect(tx, ty, tw, th), Qt.AlignmentFlag.AlignCenter, text)
