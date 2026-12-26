"""Interactive Exiled-Exchange-2-style Price Check popup with clickable stat checkboxes & live Trade2 listings."""

from __future__ import annotations

import logging
import re
import webbrowser
from typing import Optional

from PyQt6.QtCore import QPoint, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..models import (
    EconomyRates,
    InteractiveStatOption,
    ParsedClipboardItem,
    TradeListingQuote,
    format_price,
)
from ..trade_api import PoE2TradeClient, _extract_weapon_dps

logger = logging.getLogger(__name__)

_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")

_RARITY_COLORS: dict[str, str] = {
    "Unique": "#E07A38",
    "Rare": "#FACC15",
    "Magic": "#7DA6FF",
    "Normal": "#E5E7EB",
}

_KIND_BADGES: dict[str, tuple[str, str, str]] = {
    # kind -> (short_label, text_color, bg_color)
    "skill": ("SKILL", "#22D3EE", "#083344"),
    "desecrated": ("DESEC", "#4ADE80", "#052E16"),
    "fractured": ("FRACT", "#FBBF24", "#451A03"),
    "rune": ("RUNE", "#2DD4BF", "#042F2E"),
    "implicit": ("IMP", "#93C5FD", "#172554"),
    "enchant": ("ENCH", "#D8B4FE", "#3B0764"),
    "explicit": ("EXP", "#CBD5E1", "#1E293B"),
}

POPUP_STYLESHEET = """
QWidget#PriceCheckPopup {
    background-color: #0B0F19;
    border: 2px solid #C9A25B;
    border-radius: 8px;
}
QLabel {
    color: #E2E8F0;
    background: transparent;
    font-family: "Segoe UI", sans-serif;
}
QCheckBox {
    color: #E2E8F0;
    spacing: 6px;
    font-size: 11px;
    background: transparent;
}
QCheckBox:disabled {
    color: #64748B;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 3px;
    border: 1px solid #475569;
    background-color: #131B2E;
}
QCheckBox::indicator:checked {
    background-color: #B45309;
    border-color: #FBBF24;
}
QSpinBox, QComboBox {
    background-color: #131B2E;
    border: 1px solid #334155;
    border-radius: 4px;
    color: #F8FAFC;
    padding: 2px 5px;
    font-size: 11px;
}
QPushButton {
    background-color: #1A2233;
    border: 1px solid #3B465E;
    border-radius: 4px;
    padding: 4px 10px;
    color: #F3F4F6;
    font-weight: 600;
    font-size: 11px;
}
QPushButton:hover {
    background-color: #243047;
    border-color: #C9A25B;
}
QPushButton#primaryBtn {
    background-color: #7C2D12;
    border: 1px solid #D97706;
    color: #FEF3C7;
}
QPushButton#primaryBtn:hover {
    background-color: #9A3412;
}
QPushButton#closeBtn {
    background-color: transparent;
    border: none;
    color: #94A3B8;
    font-size: 14px;
    font-weight: 700;
    padding: 2px 6px;
}
QPushButton#closeBtn:hover {
    color: #FEF08A;
}
QScrollArea {
    border: 1px solid #1E293B;
    border-radius: 5px;
    background-color: #0E1424;
}
"""


class _CustomTradeSearchThread(QThread):
    finished_quote = pyqtSignal(int, object)  # (search_seq, TradeListingQuote)

    def __init__(
        self,
        seq: int,
        trade_client: PoE2TradeClient,
        item: ParsedClipboardItem,
        selected_stats: list[InteractiveStatOption],
        league: str,
        rates: EconomyRates,
        status_option: str,
        use_base_type: bool,
        min_ilvl: Optional[int],
        min_sockets: Optional[int],
        min_es: Optional[int],
        min_dps: Optional[int],
        corrupted_filter: Optional[str],
    ) -> None:
        super().__init__()
        self.seq = seq
        self.trade_client = trade_client
        self.item = item
        self.selected_stats = selected_stats
        self.league = league
        self.rates = rates
        self.status_option = status_option
        self.use_base_type = use_base_type
        self.min_ilvl = min_ilvl
        self.min_sockets = min_sockets
        self.min_es = min_es
        self.min_dps = min_dps
        self.corrupted_filter = corrupted_filter

    def run(self) -> None:
        try:
            quote = self.trade_client.search_custom_filters(
                item=self.item,
                selected_stats=self.selected_stats,
                league=self.league,
                rates=self.rates,
                status_option=self.status_option,
                use_base_type=self.use_base_type,
                min_ilvl=self.min_ilvl,
                min_sockets=self.min_sockets,
                min_es=self.min_es,
                min_dps=self.min_dps,
                corrupted_filter=self.corrupted_filter,
            )
            self.finished_quote.emit(self.seq, quote)
        except Exception as exc:
            logger.exception("Custom Trade2 search thread failed")
            self.finished_quote.emit(
                self.seq,
                TradeListingQuote(error_reason=str(exc)),
            )


class PriceCheckPopup(QWidget):
    """Floating interactive Trade2 price checker with clickable stat checkboxes & live listing rows."""

    trade_url_changed = pyqtSignal(str)

    def __init__(self, trade_client: PoE2TradeClient) -> None:
        super().__init__(None)
        self.trade_client = trade_client
        self._item: Optional[ParsedClipboardItem] = None
        self._league: str = ""
        self._rates: Optional[EconomyRates] = None
        self._display_unit: str = "auto"
        self._base_floor_label: str = ""
        self._current_trade_url: str = ""
        self._search_seq: int = 0
        self._workers: list[_CustomTradeSearchThread] = []
        self._drag_offset: Optional[QPoint] = None

        # Row bindings: [(InteractiveStatOption, QCheckBox, Optional[QSpinBox])]
        self._stat_rows: list[tuple[InteractiveStatOption, QCheckBox, Optional[QSpinBox]]] = []

        self.setObjectName("PriceCheckPopup")
        self.setWindowTitle("PoE 2 Price Check")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(POPUP_STYLESHEET)
        self.setFixedWidth(455)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(320)
        self._debounce.timeout.connect(self.run_search)

        self._build_layout()

    def _build_layout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(7)

        # Header
        head = QHBoxLayout()
        head.setSpacing(6)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.title_label = QLabel("")
        self.title_label.setStyleSheet("font-size: 14px; font-weight: 700;")
        self.subtitle_label = QLabel("")
        self.subtitle_label.setStyleSheet("font-size: 11px; color: #94A3B8;")
        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)
        head.addLayout(title_col, 1)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("closeBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.clicked.connect(self.hide)
        head.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # Property toggles + Status selector
        prop_row = QHBoxLayout()
        prop_row.setSpacing(8)
        self.base_cb = QCheckBox("Base exacta")
        self.base_cb.stateChanged.connect(self._schedule_search)
        prop_row.addWidget(self.base_cb)

        self.ilvl_cb = QCheckBox("i80+")
        self.ilvl_cb.stateChanged.connect(self._schedule_search)
        prop_row.addWidget(self.ilvl_cb)

        self.equip_cb = QCheckBox("ES/DPS")
        self.equip_cb.stateChanged.connect(self._schedule_search)
        prop_row.addWidget(self.equip_cb)

        self.sockets_cb = QCheckBox("Sockets")
        self.sockets_cb.stateChanged.connect(self._schedule_search)
        prop_row.addWidget(self.sockets_cb)

        self.corrupted_cb = QCheckBox("Corrupto")
        self.corrupted_cb.stateChanged.connect(self._schedule_search)
        prop_row.addWidget(self.corrupted_cb)

        prop_row.addStretch(1)

        self.status_combo = QComboBox()
        self.status_combo.addItem("Buyout", "securable")
        self.status_combo.addItem("Online", "available")
        self.status_combo.addItem("Todos", "any")
        self.status_combo.setFixedWidth(78)
        self.status_combo.currentIndexChanged.connect(self._schedule_search)
        prop_row.addWidget(self.status_combo)
        root.addLayout(prop_row)

        # Stat section header
        stat_bar = QHBoxLayout()
        stat_hdr = QLabel("Marca los stats clave (mínimo editable):")
        stat_hdr.setStyleSheet("font-size: 11px; font-weight: 600; color: #C9A25B;")
        stat_bar.addWidget(stat_hdr)
        stat_bar.addStretch(1)

        btn_auto = QPushButton("Auto")
        btn_auto.setFixedHeight(22)
        btn_auto.clicked.connect(self._select_smart_defaults)
        stat_bar.addWidget(btn_auto)

        btn_clear = QPushButton("Limpiar")
        btn_clear.setFixedHeight(22)
        btn_clear.clicked.connect(self._clear_all_stats)
        stat_bar.addWidget(btn_clear)
        root.addLayout(stat_bar)

        # Scrollable stat checkboxes container
        self.stats_scroll = QScrollArea()
        self.stats_scroll.setWidgetResizable(True)
        self.stats_scroll.setMaximumHeight(235)
        self.stats_container = QWidget()
        self.stats_container.setStyleSheet("background-color: #0E1424;")
        self.stats_layout = QVBoxLayout(self.stats_container)
        self.stats_layout.setContentsMargins(6, 5, 6, 5)
        self.stats_layout.setSpacing(4)
        self.stats_scroll.setWidget(self.stats_container)
        root.addWidget(self.stats_scroll)

        # Live Trade2 summary bar
        res_hdr = QHBoxLayout()
        self.price_summary_label = QLabel("Consultando PoE 2 Trade...")
        self.price_summary_label.setStyleSheet("font-size: 15px; font-weight: 800; color: #FDE68A;")
        res_hdr.addWidget(self.price_summary_label)
        res_hdr.addStretch(1)
        self.matches_label = QLabel("")
        self.matches_label.setStyleSheet("font-size: 11px; color: #94A3B8;")
        res_hdr.addWidget(self.matches_label)
        root.addLayout(res_hdr)

        # Live listings box
        self.listings_scroll = QScrollArea()
        self.listings_scroll.setWidgetResizable(True)
        self.listings_scroll.setMinimumHeight(120)
        self.listings_scroll.setMaximumHeight(210)
        self.listings_container = QWidget()
        self.listings_container.setStyleSheet("background-color: #0E1424;")
        self.listings_layout = QVBoxLayout(self.listings_container)
        self.listings_layout.setContentsMargins(6, 5, 6, 5)
        self.listings_layout.setSpacing(3)
        self.listings_scroll.setWidget(self.listings_container)
        root.addWidget(self.listings_scroll)

        # Footer action bar
        foot = QHBoxLayout()
        foot.setSpacing(6)
        self.search_btn = QPushButton("Buscar ahora")
        self.search_btn.setObjectName("primaryBtn")
        self.search_btn.clicked.connect(self.run_search)
        foot.addWidget(self.search_btn)

        self.open_trade_btn = QPushButton("Abrir en PoE 2 Trade")
        self.open_trade_btn.clicked.connect(self._open_trade_url)
        foot.addWidget(self.open_trade_btn)

        foot.addStretch(1)
        esc_btn = QPushButton("Cerrar (ESC)")
        esc_btn.clicked.connect(self.hide)
        foot.addWidget(esc_btn)
        root.addLayout(foot)

    def open_for_item(
        self,
        item: ParsedClipboardItem,
        league: str,
        rates: EconomyRates,
        screen_x: int,
        screen_y: int,
        display_unit: str = "auto",
        base_floor_label: str = "",
    ) -> None:
        """Populate popup with all mods on the item, position near cursor, and launch initial Trade2 search."""
        self._item = item
        self._league = league
        self._rates = rates
        self._display_unit = display_unit
        self._base_floor_label = base_floor_label
        self._current_trade_url = ""

        # Header
        rcol = _RARITY_COLORS.get(item.rarity, "#E5E7EB")
        self.title_label.setText(item.name or item.base_type or "Item")
        self.title_label.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {rcol};")
        sub_parts = []
        if item.base_type and item.base_type != item.name:
            sub_parts.append(item.base_type)
        if item.item_class:
            sub_parts.append(item.item_class)
        if item.item_level:
            sub_parts.append(f"ilvl {item.item_level}")
        if base_floor_label:
            sub_parts.append(f"Base ninja: {base_floor_label}")
        self.subtitle_label.setText(" · ".join(sub_parts))

        # Property checkboxes (suppress signals while configuring)
        for cb in (self.base_cb, self.ilvl_cb, self.equip_cb, self.sockets_cb, self.corrupted_cb):
            cb.blockSignals(True)
            cb.setChecked(False)

        if item.rarity == "Unique":
            self.base_cb.hide()
        else:
            self.base_cb.setText(f"Base: {item.base_type[:18]}" if item.base_type else "Base exacta")
            self.base_cb.setVisible(bool(item.base_type))

        if item.item_level >= 75:
            self.ilvl_cb.setText(f"i{item.item_level}+")
            self.ilvl_cb.show()
        else:
            self.ilvl_cb.hide()

        # ES or Weapon DPS quick toggle
        self._equip_kind = ""
        self._equip_min_val = 0
        dps = _extract_weapon_dps(item)
        es_m = _NUM_RE.search(item.properties.get("Energy Shield", ""))
        es_val = float(es_m.group(0)) if es_m else 0.0
        if dps >= 200:
            self._equip_kind = "dps"
            self._equip_min_val = int(round(dps * 0.85))
            self.equip_cb.setText(f"{self._equip_min_val}+ DPS")
            self.equip_cb.show()
        elif es_val >= 120:
            self._equip_kind = "es"
            self._equip_min_val = int(round(es_val * 0.85))
            self.equip_cb.setText(f"{self._equip_min_val}+ ES")
            self.equip_cb.show()
        else:
            self.equip_cb.hide()

        if item.sockets >= 2:
            self.sockets_cb.setText(f"{item.sockets}+ Sock")
            self.sockets_cb.setChecked(item.rarity == "Unique" and item.sockets >= 2)
            self.sockets_cb.show()
        else:
            self.sockets_cb.hide()

        if item.corrupted:
            self.corrupted_cb.setChecked(False)
            self.corrupted_cb.show()
        else:
            self.corrupted_cb.hide()

        for cb in (self.base_cb, self.ilvl_cb, self.equip_cb, self.sockets_cb, self.corrupted_cb):
            cb.blockSignals(False)

        # Build stat checkbox rows
        self._clear_layout(self.stats_layout)
        self._stat_rows.clear()
        options = self.trade_client.extract_interactive_stats(item)
        self._default_checked_indices = {i for i, o in enumerate(options) if o.checked}

        for opt in options:
            row_w = QWidget()
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(2, 1, 2, 1)
            row_l.setSpacing(6)

            tag_txt, tag_fg, tag_bg = _KIND_BADGES.get(opt.mod_kind, _KIND_BADGES["explicit"])
            badge = QLabel(tag_txt)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedWidth(44)
            badge.setStyleSheet(
                f"font-size: 9px; font-weight: 700; color: {tag_fg}; background-color: {tag_bg}; "
                f"border-radius: 3px; padding: 2px 3px;"
            )
            row_l.addWidget(badge)

            cb = QCheckBox(opt.mod_text)
            cb.setChecked(opt.checked)
            if not opt.trade_ids:
                cb.setEnabled(False)
                cb.setToolTip("Mod sin ID en catálogo Trade2 (verifica idioma en inglés)")
            cb.stateChanged.connect(self._schedule_search)
            row_l.addWidget(cb, 1)

            spin: Optional[QSpinBox] = None
            if opt.rolled_value is not None and opt.rolled_value >= 1.0 and opt.trade_ids:
                spin = QSpinBox()
                spin.setRange(1, 99999)
                spin.setValue(int(round(opt.min_value or opt.rolled_value)))
                spin.setFixedWidth(58)
                spin.setToolTip(f"Mínimo en Trade2 (roll actual: {opt.rolled_value:g})")
                spin.valueChanged.connect(self._schedule_search)
                row_l.addWidget(spin)

            self.stats_layout.addWidget(row_w)
            self._stat_rows.append((opt, cb, spin))

        if not options:
            empty_lbl = QLabel("Sin modificadores detectados en este ítem.")
            empty_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; padding: 6px;")
            self.stats_layout.addWidget(empty_lbl)
        self.stats_layout.addStretch(1)

        # Position near cursor (DPI-aware & clamped to screen)
        self.adjustSize()
        self._position_near_cursor(screen_x, screen_y)
        self.show()
        self.raise_()
        self.activateWindow()

        # Run initial live Trade2 search immediately
        self.run_search()

    def _position_near_cursor(self, phys_x: int, phys_y: int) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            self.move(max(12, phys_x + 20), max(12, phys_y - 100))
            return
        dpr = float(self.devicePixelRatioF()) or 1.0
        lx = int(round(phys_x / dpr))
        ly = int(round(phys_y / dpr))
        geo = screen.availableGeometry()
        pw = self.width()
        ph = max(self.height(), 460)

        gx = lx + 22
        if gx + pw > geo.right() - 10:
            gx = lx - pw - 22
        gx = max(geo.left() + 10, min(gx, geo.right() - pw - 10))
        gy = max(geo.top() + 10, min(ly - ph // 3, geo.bottom() - ph - 10))
        self.move(gx, gy)

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _select_smart_defaults(self) -> None:
        for i, (_opt, cb, _spin) in enumerate(self._stat_rows):
            if cb.isEnabled():
                cb.blockSignals(True)
                cb.setChecked(i in self._default_checked_indices)
                cb.blockSignals(False)
        self.run_search()

    def _clear_all_stats(self) -> None:
        for _opt, cb, _spin in self._stat_rows:
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        self.run_search()

    def _schedule_search(self) -> None:
        if self._item is not None:
            self._debounce.start()

    def _gather_selected_stats(self) -> list[InteractiveStatOption]:
        out: list[InteractiveStatOption] = []
        for opt, cb, spin in self._stat_rows:
            opt_copy = InteractiveStatOption(
                mod_text=opt.mod_text,
                mod_kind=opt.mod_kind,
                trade_ids=list(opt.trade_ids),
                rolled_value=opt.rolled_value,
                min_value=float(spin.value()) if spin is not None else opt.min_value,
                checked=cb.isChecked() and cb.isEnabled(),
                priority=opt.priority,
            )
            out.append(opt_copy)
        return out

    def run_search(self) -> None:
        self._debounce.stop()
        if self._item is None or self._rates is None:
            return

        selected_stats = self._gather_selected_stats()
        status_opt = str(self.status_combo.currentData() or "securable")
        use_base = self.base_cb.isVisible() and self.base_cb.isChecked()
        min_ilvl = self._item.item_level if (self.ilvl_cb.isVisible() and self.ilvl_cb.isChecked()) else None
        min_sockets = self._item.sockets if (self.sockets_cb.isVisible() and self.sockets_cb.isChecked()) else None
        min_es = (
            self._equip_min_val
            if (self.equip_cb.isVisible() and self.equip_cb.isChecked() and self._equip_kind == "es")
            else None
        )
        min_dps = (
            self._equip_min_val
            if (self.equip_cb.isVisible() and self.equip_cb.isChecked() and self._equip_kind == "dps")
            else None
        )
        corrupted_filter = "true" if (self.corrupted_cb.isVisible() and self.corrupted_cb.isChecked()) else None

        self._search_seq += 1
        seq = self._search_seq

        self.price_summary_label.setText("Consultando PoE 2 Trade...")
        self.price_summary_label.setStyleSheet("font-size: 14px; font-weight: 700; color: #FDE68A;")
        self.matches_label.setText("Buscando ofertas en vivo...")
        self._clear_layout(self.listings_layout)
        wait_lbl = QLabel("Cargando ofertas desde pathofexile.com/api/trade2...")
        wait_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; padding: 10px;")
        self.listings_layout.addWidget(wait_lbl)
        self.listings_layout.addStretch(1)

        self._workers = [w for w in self._workers if w.isRunning()]
        worker = _CustomTradeSearchThread(
            seq=seq,
            trade_client=self.trade_client,
            item=self._item,
            selected_stats=selected_stats,
            league=self._league,
            rates=self._rates,
            status_option=status_opt,
            use_base_type=use_base,
            min_ilvl=min_ilvl,
            min_sockets=min_sockets,
            min_es=min_es,
            min_dps=min_dps,
            corrupted_filter=corrupted_filter,
        )
        worker.finished_quote.connect(self._on_search_finished)
        self._workers.append(worker)
        worker.start()

    def _on_search_finished(self, seq: int, quote: TradeListingQuote) -> None:
        if seq != self._search_seq or self._rates is None:
            return

        if quote.search_url:
            self._current_trade_url = quote.search_url
            self.trade_url_changed.emit(quote.search_url)

        self._clear_layout(self.listings_layout)

        if quote.median_exalted is not None:
            med_ex = quote.median_exalted
            med_div = med_ex / max(1.0, self._rates.exalted_per_divine)
            lbl, tier = format_price(med_ex, med_div, display_unit=self._display_unit)
            tier_color = {
                "divine": "#FEF08A",
                "high": "#FBBF24",
                "mid": "#FDE047",
                "low": "#E2E8F0",
            }.get(tier, "#E2E8F0")
            self.price_summary_label.setText(f"~{lbl}")
            self.price_summary_label.setStyleSheet(f"font-size: 16px; font-weight: 800; color: {tier_color};")
            st_txt = "Buyout" if quote.status_option == "securable" else ("Online" if quote.status_option == "available" else "Todos")
            self.matches_label.setText(f"{quote.total_matches} ofertas ({st_txt})")
        else:
            err = quote.error_reason or "0 ofertas"
            self.price_summary_label.setText("Sin ofertas exactas")
            self.price_summary_label.setStyleSheet("font-size: 14px; font-weight: 700; color: #F87171;")
            self.matches_label.setText(err)
            hint = QLabel(
                f"{err}.\nTip: desmarca 1 stat o baja el mínimo para ampliar la búsqueda."
            )
            hint.setWordWrap(True)
            hint.setStyleSheet("color: #CBD5E1; font-size: 11px; padding: 10px;")
            self.listings_layout.addWidget(hint)
            self.listings_layout.addStretch(1)
            return

        for idx, entry in enumerate(quote.listings[:9]):
            row = QFrame()
            bg = "#131C30" if idx % 2 == 0 else "#0F172A"
            row.setStyleSheet(f"QFrame {{ background-color: {bg}; border-radius: 4px; }}")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(8, 3, 8, 3)
            rl.setSpacing(8)

            pcol = "#FEF08A" if entry.price_currency in {"divine", "mirror"} else (
                "#FBBF24" if entry.exalted_value >= 50 else "#E2E8F0"
            )
            p_lbl = QLabel(entry.price_label)
            p_lbl.setFixedWidth(58)
            p_lbl.setStyleSheet(f"font-size: 12px; font-weight: 800; color: {pcol};")
            rl.addWidget(p_lbl)

            age_lbl = QLabel(entry.indexed_ago or "—")
            age_lbl.setFixedWidth(34)
            age_lbl.setStyleSheet("font-size: 10px; color: #94A3B8;")
            rl.addWidget(age_lbl)

            info_lbl = QLabel(entry.item_summary or "—")
            info_lbl.setStyleSheet("font-size: 10px; color: #CBD5E1;")
            rl.addWidget(info_lbl, 1)

            seller_lbl = QLabel(entry.account_name[:18] if entry.account_name else "")
            seller_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            seller_lbl.setStyleSheet("font-size: 10px; color: #64748B;")
            rl.addWidget(seller_lbl)

            self.listings_layout.addWidget(row)

        self.listings_layout.addStretch(1)

    def _open_trade_url(self) -> None:
        if self._current_trade_url:
            webbrowser.open(self._current_trade_url)
        elif self._item is not None and self._league:
            url = self.trade_client.build_prefiltered_url(self._item, self._league)
            webbrowser.open(url)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
