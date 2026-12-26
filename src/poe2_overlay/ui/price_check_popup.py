"""Interactive Exiled-Exchange-2-style Price Check popup with full selectable item attributes & official currency icons."""

from __future__ import annotations

import logging
import webbrowser
from typing import Optional, Union

from PyQt6.QtCore import QPoint, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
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
    format_price_parts,
)
from ..trade_api import PoE2TradeClient, extract_item_equipment_values
from .currency_icons import CurrencyIconCache, currency_display_color, normalize_currency_key

logger = logging.getLogger(__name__)

_RARITY_COLORS: dict[str, str] = {
    "Unique": "#E07A38",
    "Rare": "#FACC15",
    "Magic": "#7DA6FF",
    "Normal": "#E5E7EB",
}

_KIND_BADGES: dict[str, tuple[str, str, str]] = {
    "skill": ("SKILL", "#22D3EE", "#083344"),
    "desecrated": ("DESEC", "#4ADE80", "#052E16"),
    "fractured": ("FRACT", "#FBBF24", "#451A03"),
    "rune": ("RUNE", "#2DD4BF", "#042F2E"),
    "implicit": ("IMP", "#93C5FD", "#172554"),
    "enchant": ("ENCH", "#D8B4FE", "#3B0764"),
    "explicit": ("EXP", "#CBD5E1", "#1E293B"),
}

# Selectable item equipment/property metadata: (key, label, is_float, default_ratio)
_EQUIP_ATTR_META: list[tuple[str, str, bool, float]] = [
    ("ilvl", "Item Level", False, 1.0),
    ("quality", "Quality %", False, 1.0),
    ("rune_sockets", "Sockets", False, 1.0),
    ("es", "Energy Shield", False, 0.85),
    ("ar", "Armour", False, 0.85),
    ("ev", "Evasion", False, 0.85),
    ("spirit", "Spirit", False, 0.85),
    ("block", "Block %", False, 0.90),
    ("dps", "Total DPS", False, 0.85),
    ("pdps", "Phys DPS", False, 0.85),
    ("edps", "Ele DPS", False, 0.85),
    ("crit", "Crit %", True, 0.90),
    ("aps", "APS", True, 0.95),
]

POPUP_STYLESHEET = """
QWidget#PriceCheckPopup {
    background-color: #090D16;
    border: 2px solid #C9A25B;
    border-radius: 10px;
}
QFrame#HeaderCard {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #171F33, stop:1 #0D1220);
    border: 1px solid #2A3550;
    border-radius: 7px;
}
QFrame#HeroPriceCard {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1B150E, stop:0.5 #151B2B, stop:1 #0F1524);
    border: 1px solid #C9A25B;
    border-radius: 7px;
}
QFrame#AttrCard {
    background-color: #0E1424;
    border: 1px solid #1E293B;
    border-radius: 6px;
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
QSpinBox, QDoubleSpinBox, QComboBox {
    background-color: #131B2E;
    border: 1px solid #334155;
    border-radius: 4px;
    color: #F8FAFC;
    padding: 2px 5px;
    font-size: 11px;
}
QPushButton {
    background-color: #182133;
    border: 1px solid #38445E;
    border-radius: 5px;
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
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #9A3412, stop:1 #7C2D12);
    border: 1px solid #F59E0B;
    color: #FEF3C7;
}
QPushButton#primaryBtn:hover {
    background-color: #B45309;
}
QPushButton#closeBtn {
    background-color: transparent;
    border: none;
    color: #94A3B8;
    font-size: 15px;
    font-weight: 700;
    padding: 2px 6px;
}
QPushButton#closeBtn:hover {
    color: #FEF08A;
}
QScrollArea {
    border: 1px solid #1E293B;
    border-radius: 6px;
    background-color: #0D1322;
}
QScrollBar:vertical {
    background: #0B101C;
    width: 7px;
    border-radius: 3px;
}
QScrollBar::handle:vertical {
    background: #334155;
    border-radius: 3px;
    min-height: 20px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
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
        corrupted_filter: Optional[str],
        equip_filters: dict[str, float],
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
        self.corrupted_filter = corrupted_filter
        self.equip_filters = equip_filters

    def run(self) -> None:
        try:
            quote = self.trade_client.search_custom_filters(
                item=self.item,
                selected_stats=self.selected_stats,
                league=self.league,
                rates=self.rates,
                status_option=self.status_option,
                use_base_type=self.use_base_type,
                corrupted_filter=self.corrupted_filter,
                equip_filters=self.equip_filters,
            )
            self.finished_quote.emit(self.seq, quote)
        except Exception as exc:
            logger.exception("Custom Trade2 search thread failed")
            self.finished_quote.emit(self.seq, TradeListingQuote(error_reason=str(exc)))


class PriceCheckPopup(QWidget):
    """Floating interactive Trade2 price checker with full selectable attributes, stat checkboxes, and currency icons."""

    trade_url_changed = pyqtSignal(str)

    def __init__(
        self,
        trade_client: PoE2TradeClient,
        icon_cache: Optional[CurrencyIconCache] = None,
    ) -> None:
        super().__init__(None)
        self.trade_client = trade_client
        self.icon_cache = icon_cache or CurrencyIconCache()
        self._item: Optional[ParsedClipboardItem] = None
        self._league: str = ""
        self._rates: Optional[EconomyRates] = None
        self._display_unit: str = "auto"
        self._base_floor_ex: Optional[float] = None
        self._base_floor_div: Optional[float] = None
        self._current_trade_url: str = ""
        self._search_seq: int = 0
        self._workers: list[_CustomTradeSearchThread] = []
        self._drag_offset: Optional[QPoint] = None

        # Bindings:
        #   _equip_rows: [(key, QCheckBox, Union[QSpinBox, QDoubleSpinBox])]
        #   _stat_rows:  [(InteractiveStatOption, QCheckBox, Optional[QSpinBox])]
        self._equip_rows: list[tuple[str, QCheckBox, Union[QSpinBox, QDoubleSpinBox]]] = []
        self._stat_rows: list[tuple[InteractiveStatOption, QCheckBox, Optional[QSpinBox]]] = []
        self._default_checked_indices: set[int] = set()

        self.setObjectName("PriceCheckPopup")
        self.setWindowTitle("PoE 2 Price Check")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(POPUP_STYLESHEET)
        self.setFixedWidth(485)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(300)
        self._debounce.timeout.connect(self.run_search)

        self._build_layout()

    def _build_layout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(11, 10, 11, 10)
        root.setSpacing(7)

        # 1. Rarity-accented Item Header Card
        self.header_card = QFrame()
        self.header_card.setObjectName("HeaderCard")
        hc_lay = QHBoxLayout(self.header_card)
        hc_lay.setContentsMargins(10, 7, 8, 7)
        hc_lay.setSpacing(6)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.title_label = QLabel("")
        self.title_label.setStyleSheet("font-size: 14px; font-weight: 800;")
        self.subtitle_label = QLabel("")
        self.subtitle_label.setStyleSheet("font-size: 11px; color: #94A3B8;")
        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)
        hc_lay.addLayout(title_col, 1)

        self.status_combo = QComboBox()
        self.status_combo.addItem("Buyout", "securable")
        self.status_combo.addItem("Online", "available")
        self.status_combo.addItem("Todos", "any")
        self.status_combo.setFixedWidth(78)
        self.status_combo.currentIndexChanged.connect(self._schedule_search)
        hc_lay.addWidget(self.status_combo)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("closeBtn")
        close_btn.setFixedSize(26, 26)
        close_btn.clicked.connect(self.hide)
        hc_lay.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addWidget(self.header_card)

        # 2. Selectable Item Attributes Card (Base, Corrupted, ilvl, Quality, ES, AR, EV, Spirit, Block, DPS, Crit, APS, Sockets)
        self.attr_card = QFrame()
        self.attr_card.setObjectName("AttrCard")
        attr_outer = QVBoxLayout(self.attr_card)
        attr_outer.setContentsMargins(8, 6, 8, 6)
        attr_outer.setSpacing(5)

        top_toggles = QHBoxLayout()
        top_toggles.setSpacing(10)
        attr_title = QLabel("Atributos del ítem:")
        attr_title.setStyleSheet("font-size: 11px; font-weight: 700; color: #C9A25B;")
        top_toggles.addWidget(attr_title)

        self.base_cb = QCheckBox("Base exacta")
        self.base_cb.stateChanged.connect(self._schedule_search)
        top_toggles.addWidget(self.base_cb)

        top_toggles.addStretch(1)

        self.corrupted_combo = QComboBox()
        self.corrupted_combo.addItem("Corr: Cualq.", "")
        self.corrupted_combo.addItem("Corrupto: Sí", "true")
        self.corrupted_combo.addItem("Corrupto: No", "false")
        self.corrupted_combo.setFixedWidth(98)
        self.corrupted_combo.currentIndexChanged.connect(self._schedule_search)
        top_toggles.addWidget(self.corrupted_combo)
        attr_outer.addLayout(top_toggles)

        self.attr_grid_widget = QWidget()
        self.attr_grid_widget.setStyleSheet("background: transparent;")
        self.attr_grid = QGridLayout(self.attr_grid_widget)
        self.attr_grid.setContentsMargins(0, 0, 0, 0)
        self.attr_grid.setHorizontalSpacing(10)
        self.attr_grid.setVerticalSpacing(4)
        attr_outer.addWidget(self.attr_grid_widget)
        root.addWidget(self.attr_card)

        # 3. Modifiers section header + Auto / Todo / Limpiar buttons
        stat_bar = QHBoxLayout()
        stat_hdr = QLabel("Modificadores (selecciona cualquier stat y ajusta mínimo):")
        stat_hdr.setStyleSheet("font-size: 11px; font-weight: 700; color: #C9A25B;")
        stat_bar.addWidget(stat_hdr)
        stat_bar.addStretch(1)

        btn_auto = QPushButton("Auto")
        btn_auto.setFixedHeight(22)
        btn_auto.clicked.connect(self._select_smart_defaults)
        stat_bar.addWidget(btn_auto)

        btn_all = QPushButton("Todo")
        btn_all.setFixedHeight(22)
        btn_all.clicked.connect(self._select_all_stats)
        stat_bar.addWidget(btn_all)

        btn_clear = QPushButton("Limpiar")
        btn_clear.setFixedHeight(22)
        btn_clear.clicked.connect(self._clear_all_stats)
        stat_bar.addWidget(btn_clear)
        root.addLayout(stat_bar)

        self.stats_scroll = QScrollArea()
        self.stats_scroll.setWidgetResizable(True)
        self.stats_scroll.setMaximumHeight(205)
        self.stats_container = QWidget()
        self.stats_container.setStyleSheet("background-color: #0D1322;")
        self.stats_layout = QVBoxLayout(self.stats_container)
        self.stats_layout.setContentsMargins(6, 5, 6, 5)
        self.stats_layout.setSpacing(4)
        self.stats_scroll.setWidget(self.stats_container)
        root.addWidget(self.stats_scroll)

        # 4. Hero Price Summary Card with BIG official currency icon!
        self.hero_card = QFrame()
        self.hero_card.setObjectName("HeroPriceCard")
        hero_l = QHBoxLayout(self.hero_card)
        hero_l.setContentsMargins(12, 8, 12, 8)
        hero_l.setSpacing(8)

        self.hero_price_label = QLabel("Consultando...")
        self.hero_price_label.setStyleSheet("font-size: 18px; font-weight: 900; color: #FEF08A;")
        hero_l.addWidget(self.hero_price_label)

        self.hero_orb_label = QLabel()
        self.hero_orb_label.setFixedSize(24, 24)
        self.hero_orb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_l.addWidget(self.hero_orb_label)

        hero_l.addStretch(1)

        right_meta = QVBoxLayout()
        right_meta.setSpacing(1)
        self.matches_label = QLabel("")
        self.matches_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.matches_label.setStyleSheet("font-size: 11px; font-weight: 600; color: #CBD5E1;")
        right_meta.addWidget(self.matches_label)

        self.base_floor_row = QWidget()
        bf_lay = QHBoxLayout(self.base_floor_row)
        bf_lay.setContentsMargins(0, 0, 0, 0)
        bf_lay.setSpacing(4)
        bf_lay.addStretch(1)
        self.base_floor_txt = QLabel("")
        self.base_floor_txt.setStyleSheet("font-size: 10px; color: #94A3B8;")
        self.base_floor_orb = QLabel()
        self.base_floor_orb.setFixedSize(14, 14)
        bf_lay.addWidget(self.base_floor_txt)
        bf_lay.addWidget(self.base_floor_orb)
        self.base_floor_row.hide()
        right_meta.addWidget(self.base_floor_row)
        hero_l.addLayout(right_meta)
        root.addWidget(self.hero_card)

        # 5. Live Trade2 Listings Table (every row shows number + real orb icon!)
        self.listings_scroll = QScrollArea()
        self.listings_scroll.setWidgetResizable(True)
        self.listings_scroll.setMinimumHeight(125)
        self.listings_scroll.setMaximumHeight(205)
        self.listings_container = QWidget()
        self.listings_container.setStyleSheet("background-color: #0D1322;")
        self.listings_layout = QVBoxLayout(self.listings_container)
        self.listings_layout.setContentsMargins(6, 5, 6, 5)
        self.listings_layout.setSpacing(3)
        self.listings_scroll.setWidget(self.listings_container)
        root.addWidget(self.listings_scroll)

        # 6. Footer action bar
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
        base_floor_ex: Optional[float] = None,
        base_floor_div: Optional[float] = None,
    ) -> None:
        """Populate popup with ALL attributes & mods on the item, position near cursor, and run live search."""
        self._item = item
        self._league = league
        self._rates = rates
        self._display_unit = display_unit
        self._base_floor_ex = base_floor_ex
        self._base_floor_div = base_floor_div
        self._current_trade_url = ""

        # Header styling
        rcol = _RARITY_COLORS.get(item.rarity, "#E5E7EB")
        self.title_label.setText(item.name or item.base_type or "Item")
        self.title_label.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {rcol};")
        sub_parts = []
        if item.base_type and item.base_type != item.name:
            sub_parts.append(item.base_type)
        if item.item_class:
            sub_parts.append(item.item_class)
        if item.item_level:
            sub_parts.append(f"ilvl {item.item_level}")
        if item.corrupted:
            sub_parts.append("Corrupted")
        self.subtitle_label.setText(" · ".join(sub_parts))

        # Unique poe.ninja base floor indicator (with real currency icon!)
        if base_floor_ex is not None and base_floor_div is not None:
            bf_amt, bf_cur, _ = format_price_parts(
                base_floor_ex,
                base_floor_div,
                display_unit=display_unit,
                divine_per_mirror=rates.divine_per_mirror,
            )
            self.base_floor_txt.setText(f"Base poe.ninja: {bf_amt}")
            self.base_floor_orb.setPixmap(self.icon_cache.get_pixmap(bf_cur, 14))
            self.base_floor_row.show()
        else:
            self.base_floor_row.hide()

        # Base & Corrupted controls
        self.base_cb.blockSignals(True)
        self.base_cb.setChecked(False)
        if item.rarity == "Unique" or not item.base_type:
            self.base_cb.hide()
        else:
            self.base_cb.setText(f"Base: {item.base_type[:20]}")
            self.base_cb.show()
        self.base_cb.blockSignals(False)

        self.corrupted_combo.blockSignals(True)
        self.corrupted_combo.setCurrentIndex(0)  # Default "Cualq." so it doesn't over-restrict
        self.corrupted_combo.blockSignals(False)

        # Build 2-column selectable Equipment/Item Attributes grid
        self._clear_grid_layout(self.attr_grid)
        self._equip_rows.clear()
        eq_vals = extract_item_equipment_values(item)

        grid_idx = 0
        for key, label, is_float, ratio in _EQUIP_ATTR_META:
            val = eq_vals.get(key)
            if val is None or val <= 0:
                continue
            cell = QWidget()
            cell_l = QHBoxLayout(cell)
            cell_l.setContentsMargins(0, 0, 0, 0)
            cell_l.setSpacing(5)

            cb = QCheckBox(label)
            # Pre-check extra sockets on Uniques only
            if key == "rune_sockets" and item.rarity == "Unique" and val >= 2:
                cb.setChecked(True)
            cb.stateChanged.connect(self._schedule_search)
            cell_l.addWidget(cb, 1)

            spin: Union[QSpinBox, QDoubleSpinBox]
            if is_float:
                spin = QDoubleSpinBox()
                spin.setDecimals(2)
                spin.setSingleStep(0.1)
                spin.setRange(0.1, 999.0)
                spin.setValue(round(val * ratio, 2))
            else:
                spin = QSpinBox()
                spin.setRange(1, 99999)
                default_v = int(val) if ratio >= 0.99 else max(1, int(round(val * ratio)))
                spin.setValue(default_v)
            spin.setFixedWidth(60)
            spin.setToolTip(f"Mínimo en Trade2 (valor del ítem: {val:g})")
            spin.valueChanged.connect(self._schedule_search)
            cell_l.addWidget(spin)

            self.attr_grid.addWidget(cell, grid_idx // 2, grid_idx % 2)
            self._equip_rows.append((key, cb, spin))
            grid_idx += 1

        self.attr_grid_widget.setVisible(grid_idx > 0)

        # Build selectable Modifiers list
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
            cb.setToolTip(opt.mod_text)
            if not opt.trade_ids:
                cb.setEnabled(False)
                cb.setToolTip(f"{opt.mod_text}\n(Sin ID exacto en Trade2 — asegúrate de tener PoE 2 en inglés)")
            cb.stateChanged.connect(self._schedule_search)
            row_l.addWidget(cb, 1)

            spin_mod: Optional[QSpinBox] = None
            if opt.rolled_value is not None and opt.rolled_value >= 1.0 and opt.trade_ids:
                spin_mod = QSpinBox()
                spin_mod.setRange(1, 99999)
                spin_mod.setValue(int(round(opt.min_value or opt.rolled_value)))
                spin_mod.setFixedWidth(58)
                spin_mod.setToolTip(f"Mínimo en Trade2 (roll actual: {opt.rolled_value:g})")
                spin_mod.valueChanged.connect(self._schedule_search)
                row_l.addWidget(spin_mod)

            self.stats_layout.addWidget(row_w)
            self._stat_rows.append((opt, cb, spin_mod))

        if not options:
            empty_lbl = QLabel("Sin modificadores detectados en este ítem.")
            empty_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; padding: 6px;")
            self.stats_layout.addWidget(empty_lbl)
        self.stats_layout.addStretch(1)

        self.adjustSize()
        self._position_near_cursor(screen_x, screen_y)
        self.show()
        self.raise_()
        self.activateWindow()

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
        ph = max(self.height(), 520)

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

    def _clear_grid_layout(self, layout: QGridLayout) -> None:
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

    def _select_all_stats(self) -> None:
        for _opt, cb, _spin in self._stat_rows:
            if cb.isEnabled():
                cb.blockSignals(True)
                cb.setChecked(True)
                cb.blockSignals(False)
        self.run_search()

    def _clear_all_stats(self) -> None:
        for _opt, cb, _spin in self._stat_rows:
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        for _key, cb, _spin in self._equip_rows:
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
            out.append(
                InteractiveStatOption(
                    mod_text=opt.mod_text,
                    mod_kind=opt.mod_kind,
                    trade_ids=list(opt.trade_ids),
                    rolled_value=opt.rolled_value,
                    min_value=float(spin.value()) if spin is not None else opt.min_value,
                    checked=cb.isChecked() and cb.isEnabled(),
                    priority=opt.priority,
                )
            )
        return out

    def _gather_equip_filters(self) -> dict[str, float]:
        ef: dict[str, float] = {}
        for key, cb, spin in self._equip_rows:
            if cb.isChecked():
                ef[key] = float(spin.value())
        return ef

    def run_search(self) -> None:
        self._debounce.stop()
        if self._item is None or self._rates is None:
            return

        selected_stats = self._gather_selected_stats()
        equip_filters = self._gather_equip_filters()
        status_opt = str(self.status_combo.currentData() or "securable")
        use_base = self.base_cb.isVisible() and self.base_cb.isChecked()
        corr_val = str(self.corrupted_combo.currentData() or "")
        corrupted_filter = corr_val if corr_val in {"true", "false"} else None

        self._search_seq += 1
        seq = self._search_seq

        self.hero_price_label.setText("Consultando...")
        self.hero_price_label.setStyleSheet("font-size: 16px; font-weight: 800; color: #FDE68A;")
        self.hero_orb_label.clear()
        self.matches_label.setText("Buscando ofertas en vivo...")
        self._clear_layout(self.listings_layout)
        wait_lbl = QLabel("Consultando pathofexile.com/api/trade2...")
        wait_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; padding: 12px;")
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
            corrupted_filter=corrupted_filter,
            equip_filters=equip_filters,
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
            amt_str, cur_key, tier = format_price_parts(
                med_ex,
                med_div,
                display_unit=self._display_unit,
                divine_per_mirror=self._rates.divine_per_mirror,
            )
            tier_color = {
                "mirror": "#F5D0FE",
                "divine": "#FEF08A",
                "high": "#FBBF24",
                "mid": "#FDE68A",
                "low": "#E2E8F0",
            }.get(tier, "#E2E8F0")
            self.hero_price_label.setText(f"~{amt_str}")
            self.hero_price_label.setStyleSheet(f"font-size: 20px; font-weight: 900; color: {tier_color};")
            self.hero_orb_label.setPixmap(self.icon_cache.get_pixmap(cur_key, 24))

            st_txt = (
                "Buyout"
                if quote.status_option == "securable"
                else ("Online" if quote.status_option == "available" else "Todos")
            )
            self.matches_label.setText(f"{quote.total_matches} ofertas · {st_txt}")
        else:
            err = quote.error_reason or "0 ofertas"
            self.hero_price_label.setText("Sin ofertas exactas")
            self.hero_price_label.setStyleSheet("font-size: 15px; font-weight: 800; color: #F87171;")
            self.hero_orb_label.clear()
            self.matches_label.setText(err)
            hint = QLabel(f"{err}.\nTip: desmarca 1 atributo/stat o baja un poco el mínimo.")
            hint.setWordWrap(True)
            hint.setStyleSheet("color: #CBD5E1; font-size: 11px; padding: 12px;")
            self.listings_layout.addWidget(hint)
            self.listings_layout.addStretch(1)
            return

        # Render live listings with REAL currency orb icons on every row!
        for idx, entry in enumerate(quote.listings[:9]):
            row = QFrame()
            bg = "#131C30" if idx % 2 == 0 else "#0E1525"
            row.setStyleSheet(f"QFrame {{ background-color: {bg}; border-radius: 5px; }}")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(9, 4, 9, 4)
            rl.setSpacing(6)

            cur_k = normalize_currency_key(entry.price_currency)
            pcol = currency_display_color(cur_k)
            amt_txt = f"{entry.price_amount:g}"

            p_lbl = QLabel(amt_txt)
            p_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            p_lbl.setFixedWidth(44)
            p_lbl.setStyleSheet(f"font-size: 13px; font-weight: 800; color: {pcol};")
            rl.addWidget(p_lbl)

            orb_lbl = QLabel()
            orb_lbl.setFixedSize(18, 18)
            orb_lbl.setPixmap(self.icon_cache.get_pixmap(cur_k, 18))
            orb_lbl.setToolTip(entry.price_currency.title())
            rl.addWidget(orb_lbl)

            age_lbl = QLabel(entry.indexed_ago or "—")
            age_lbl.setFixedWidth(36)
            age_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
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
