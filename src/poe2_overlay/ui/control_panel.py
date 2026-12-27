"""Compact PoE-themed 3-tab desktop control panel, Ritual reroll watcher, and loot tracker UI."""

from __future__ import annotations

import logging
import sys
import time
import webbrowser
from pathlib import Path
from typing import Optional

import numpy as np
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..alerts import find_divine_jackpots, play_divine_chime
from ..clipboard_parser import parse_poe2_clipboard, price_clipboard_item
from ..config import OverlayConfig
from ..defer_tracker import DeferredItem, DeferTracker
from ..expedition_scanner import (
    expedition_book_rect,
    is_expedition_book_open,
    is_expedition_parchment_roi,
    scan_expedition_book,
)
from ..grid_detector import (
    compute_zone_signature,
    fast_roi_might_be_dark_panel,
    is_panel_open,
    is_stash_open_in_screen,
    locate_grid_zone,
    refine_zone_grid,
)
from ..hotkeys import GlobalHotkeyManager, SENTINEL_TEXT, is_native_ctrl_c, trigger_copy_and_read_clipboard
from ..models import ClipboardPriceResult, DetectedItem, ScanZone, format_price, format_price_parts
from ..pricing import PriceCatalog, PricingClient
from ..scanner import GridItemScanner
from ..screen_capture import (
    capture_region_bgr,
    capture_screen_bgr,
    get_active_monitor_bounds,
    get_cursor_pos,
    get_primary_screen_size,
    is_poe2_foreground,
)
from ..session_tracker import SessionLootTracker
from ..trade_api import PoE2TradeClient
from ..updater import UpdateInfo, check_for_update, download_installer, launch_silent_installer
from .currency_icons import CurrencyIconCache
from .overlay_window import PriceOverlayWindow
from .price_check_popup import PriceCheckPopup
from .zone_selector import ZoneSelectorDialog

logger = logging.getLogger(__name__)

DARK_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #0D111A;
    color: #E5E7EB;
    font-family: "Segoe UI", sans-serif;
    font-size: 12px;
}
QTabWidget::pane {
    border: 1px solid #2A3244;
    border-radius: 6px;
    padding: 6px;
    background-color: #0F1420;
}
QTabBar::tab {
    background-color: #151C2B;
    color: #9CA3AF;
    padding: 7px 14px;
    border: 1px solid #2A3244;
    border-bottom: none;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    margin-right: 3px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #1F293D;
    color: #F3D287;
    border-color: #C9A25B;
}
QGroupBox {
    border: 1px solid #2A3244;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 10px;
    font-weight: 600;
    color: #E2C587;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 6px;
}
QPushButton {
    background-color: #1A2233;
    border: 1px solid #3B465E;
    border-radius: 5px;
    padding: 6px 11px;
    color: #F3F4F6;
    font-weight: 600;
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
QComboBox, QLineEdit, QDoubleSpinBox, QListWidget {
    background-color: #131926;
    border: 1px solid #2E384D;
    border-radius: 4px;
    padding: 4px 8px;
    color: #F8FAFC;
}
QLabel#statusLabel {
    background-color: #111827;
    border: 1px solid #253046;
    border-radius: 5px;
    padding: 7px 10px;
    color: #CBD5E1;
}
"""


def _make_tray_icon() -> QIcon:
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#7F1D1D"))
    p.setPen(QColor("#FBBF24"))
    p.drawRoundedRect(2, 2, 28, 28, 6, 6)
    p.setPen(QColor("#FEF08A"))
    p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "P2")
    p.end()
    return QIcon(pix)


class _PriceLoaderThread(QThread):
    status = pyqtSignal(str)
    finished_ok = pyqtSignal(object, object, list)
    failed = pyqtSignal(str)

    def __init__(
        self,
        client: PricingClient,
        trade_client: PoE2TradeClient,
        league: str,
        source: str,
        force: bool,
        ttl: int,
    ) -> None:
        super().__init__()
        self.client = client
        self.trade_client = trade_client
        self.league = league
        self.source = source
        self.force = force
        self.ttl = ttl

    def run(self) -> None:
        try:
            leagues = self.client.fetch_leagues()
            target_league = self.league if self.league in leagues else leagues[0]
            catalog = self.client.load_catalog(
                league=target_league,
                source=self.source,
                cache_ttl_minutes=self.ttl,
                force_refresh=self.force,
                progress_cb=self.status.emit,
            )
            self.client.ensure_icons(catalog, min_exalted=0.0, progress_cb=self.status.emit)
            self.status.emit("Indexando plantillas visuales y estadísticas de PoE 2 Trade...")
            try:
                self.trade_client._ensure_stats_loaded()
                self.trade_client._ensure_leagues_loaded()
            except Exception:
                pass
            scanner = GridItemScanner(catalog, min_catalog_exalted=0.0)
            self.finished_ok.emit(catalog, scanner, leagues)
        except Exception as exc:
            logger.exception("Price loader failed")
            self.failed.emit(str(exc))


class _HoverPriceThread(QThread):
    """Runs live Trade2 hover pricing in the background so F8 / Ctrl+C never freezes the UI."""

    finished_quote = pyqtSignal(int, object)  # (req_id, Optional[ClipboardPriceResult])

    def __init__(
        self,
        req_id: int,
        raw_text: str,
        catalog: PriceCatalog,
        cx: int,
        cy: int,
        display_unit: str,
        trade_client: PoE2TradeClient,
        use_live_trade: bool,
    ) -> None:
        super().__init__()
        self.req_id = req_id
        self.raw_text = raw_text
        self.catalog = catalog
        self.cx = cx
        self.cy = cy
        self.display_unit = display_unit
        self.trade_client = trade_client
        self.use_live_trade = use_live_trade

    def run(self) -> None:
        try:
            res = price_clipboard_item(
                raw_text=self.raw_text,
                catalog=self.catalog,
                screen_x=self.cx,
                screen_y=self.cy,
                display_unit=self.display_unit,
                trade_client=self.trade_client,
                use_live_trade=self.use_live_trade,
            )
            self.finished_quote.emit(self.req_id, res)
        except Exception:
            logger.exception("Hover price thread failed")
            self.finished_quote.emit(self.req_id, None)


class _GridScanThread(QThread):
    """Runs CV grid scanning off the Qt main thread so F7 never freezes the overlay or control panel."""

    finished_scan = pyqtSignal(int, object, object, object, object, float, bool)

    def __init__(
        self,
        req_id: int,
        scanner: GridItemScanner,
        screen_bgr: np.ndarray,
        ox: int,
        oy: int,
        zones: list[ScanZone],
        match_threshold: float,
        min_exalted: float,
        check_open: bool,
        read_stacks: bool,
        silent_empty: bool,
    ) -> None:
        super().__init__()
        self.req_id = req_id
        self.scanner = scanner
        self.screen_bgr = screen_bgr
        self.ox = ox
        self.oy = oy
        self.zones = zones
        self.match_threshold = match_threshold
        self.min_exalted = min_exalted
        self.check_open = check_open
        self.read_stacks = read_stacks
        self.silent_empty = silent_empty

    def run(self) -> None:
        t0 = time.perf_counter()
        refined_zones: list[ScanZone] = []
        all_detections: list[DetectedItem] = []
        active_types: set[str] = set()
        ritual_sig = None

        stash_open = is_stash_open_in_screen(self.screen_bgr)
        expedition_enabled = any(z.zone_type == "expedition" for z in self.zones)
        expedition_open = expedition_enabled and is_expedition_book_open(self.screen_bgr)

        try:
            if expedition_open:
                exp_rz, exp_dets = scan_expedition_book(
                    self.screen_bgr,
                    self.scanner.catalog,
                    min_exalted=self.min_exalted,
                )
                if exp_dets:
                    ritual_sig = compute_zone_signature(self.screen_bgr, exp_rz)
                    exp_rz.x += self.ox
                    exp_rz.y += self.oy
                    for d in exp_dets:
                        d.screen_x += self.ox
                        d.screen_y += self.oy
                    refined_zones.append(exp_rz)
                    all_detections.extend(exp_dets)
                    active_types.add("expedition")

            for zone in self.zones:
                if zone.zone_type == "expedition":
                    continue
                if zone.zone_type == "ritual" and (stash_open or expedition_open):
                    continue
                local_zone = ScanZone(
                    name=zone.name,
                    x=zone.x - self.ox,
                    y=zone.y - self.oy,
                    width=zone.width,
                    height=zone.height,
                    cols=zone.cols,
                    rows=zone.rows,
                    enabled=True,
                    zone_type=zone.zone_type,
                )
                rz, dets = self.scanner.scan_zone(
                    self.screen_bgr,
                    local_zone,
                    match_threshold=self.match_threshold,
                    min_exalted=self.min_exalted,
                    check_open=self.check_open,
                    read_stacks=self.read_stacks,
                    mark_best_pick=False,
                    auto_locate=not self.silent_empty,
                )
                if zone.zone_type == "ritual" and dets:
                    ritual_sig = compute_zone_signature(self.screen_bgr, rz)

                rz.x += self.ox
                rz.y += self.oy
                for d in dets:
                    d.screen_x += self.ox
                    d.screen_y += self.oy
                if dets:
                    refined_zones.append(rz)
                    all_detections.extend(dets)
                    active_types.add(zone.zone_type)
        except Exception:
            logger.exception("Grid scan worker failed")

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.finished_scan.emit(
            self.req_id,
            refined_zones,
            all_detections,
            active_types,
            ritual_sig,
            elapsed_ms,
            self.silent_empty,
        )


class _UpdateCheckThread(QThread):
    checked = pyqtSignal(object)  # UpdateInfo
    failed = pyqtSignal(str)

    def run(self) -> None:
        try:
            info = check_for_update(__version__)
            self.checked.emit(info)
        except Exception as exc:
            logger.debug("Update check failed: %s", exc)
            self.failed.emit(str(exc))


class _UpdateDownloadThread(QThread):
    progress = pyqtSignal(int, int)  # downloaded_bytes, total_bytes
    downloaded = pyqtSignal(str)     # installer_path
    failed = pyqtSignal(str)

    def __init__(self, info: UpdateInfo) -> None:
        super().__init__()
        self.info = info

    def run(self) -> None:
        try:
            path = download_installer(self.info, progress_cb=self.progress.emit)
            self.downloaded.emit(str(path))
        except Exception as exc:
            logger.exception("Update download failed")
            self.failed.emit(str(exc))


class ControlPanelWindow(QMainWindow):
    """Main v2 control window coordinating hotkeys, CV scanner, Trade2 live hover, Ritual watcher, and loot tracker."""

    _sig_scan_press = pyqtSignal()
    _sig_scan_release = pyqtSignal()
    _sig_filter_press = pyqtSignal()
    _sig_hover_press = pyqtSignal()
    _sig_clear_press = pyqtSignal()

    def __init__(self, config: OverlayConfig) -> None:
        super().__init__()
        self.config = config
        self.client = PricingClient()
        self.trade_client = PoE2TradeClient()
        self.tracker = SessionLootTracker()
        self.defer_tracker = DeferTracker()
        self.catalog: Optional[PriceCatalog] = None
        self.scanner: Optional[GridItemScanner] = None
        self._loader: Optional[_PriceLoaderThread] = None
        self._scan_req_id: int = 0
        self._scan_threads: list[_GridScanThread] = []
        self._scan_in_progress: bool = False
        self._last_scan_zones: list[ScanZone] = []
        self._last_scan_raw_detections: list[DetectedItem] = []
        self._last_defer_pending: list[DeferredItem] = []
        self._last_defer_returned: list[DeferredItem] = []
        self._hover_req_id: int = 0
        self._hover_threads: list[_HoverPriceThread] = []
        self._update_checker: Optional[_UpdateCheckThread] = None
        self._update_downloader: Optional[_UpdateDownloadThread] = None
        self._pending_update: Optional[UpdateInfo] = None
        self._manual_update_check: bool = False
        self._zone_dialog: Optional[ZoneSelectorDialog] = None
        self._last_trade_url: str = ""
        self._last_ritual_sig: Optional[np.ndarray] = None
        self._active_zone_types: set[str] = set()
        self._ritual_closed_streak: int = 0
        self._ritual_was_open: bool = False
        self._ritual_manually_hidden: bool = False
        self._last_alerted_jackpot: str = ""
        self._last_alerted_jackpot_set: frozenset[str] = frozenset()
        self._last_alerted_jackpot_at: float = 0.0
        self._suppress_clipboard_until: float = 0.0
        self._force_quit: bool = False
        self._tray_hint_shown: bool = False

        self.currency_icons = CurrencyIconCache()
        self.overlay = PriceOverlayWindow(
            display_unit=config.display_unit,
            show_item_names=config.show_item_names,
            show_zone_totals=config.show_zone_totals,
            badge_opacity=config.badge_opacity,
            badge_scale=config.badge_scale,
            icon_cache=self.currency_icons,
        )
        self.price_popup = PriceCheckPopup(self.trade_client, icon_cache=self.currency_icons)
        self.price_popup.trade_url_changed.connect(self._set_last_trade_url)

        self.setWindowTitle(f"PoE 2 Price Overlay v{__version__}")
        self.setWindowIcon(_make_tray_icon())
        self.setMinimumWidth(445)
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_ui()
        self._setup_tray()
        self._connect_hotkey_signals()
        self._start_hotkeys()
        self._setup_timers()
        cb = QApplication.clipboard()
        if cb is not None:
            cb.dataChanged.connect(self._on_clipboard_changed)
        self.refresh_prices(force=False)
        QTimer.singleShot(2200, lambda: self.check_for_updates(manual=False))

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setSpacing(8)

        head_row = QHBoxLayout()
        title = QLabel(f"PoE 2 Price Overlay v{__version__}")
        title.setStyleSheet("font-size: 15px; font-weight: 700; color: #F3D287;")
        head_row.addWidget(title)
        head_row.addStretch(1)

        self.check_update_btn = QPushButton("Buscar actualización")
        self.check_update_btn.clicked.connect(lambda: self.check_for_updates(manual=True))
        head_row.addWidget(self.check_update_btn)
        layout.addLayout(head_row)

        # Dynamic gold update banner (shown only when a newer release exists on GitHub)
        self.update_banner = QWidget()
        self.update_banner.setStyleSheet(
            "background-color: #451A03; border: 1px solid #F59E0B; border-radius: 6px; padding: 4px;"
        )
        ub_lay = QHBoxLayout(self.update_banner)
        ub_lay.setContentsMargins(8, 5, 8, 5)
        self.update_banner_label = QLabel("")
        self.update_banner_label.setStyleSheet("color: #FEF3C7; font-weight: 600; border: none;")
        ub_lay.addWidget(self.update_banner_label)
        ub_lay.addStretch(1)
        self.install_update_btn = QPushButton("Actualizar ahora (1 clic)")
        self.install_update_btn.setObjectName("primaryBtn")
        self.install_update_btn.clicked.connect(self._start_update_download)
        ub_lay.addWidget(self.install_update_btn)
        self.update_banner.hide()
        layout.addWidget(self.update_banner)

        self.update_progress = QProgressBar()
        self.update_progress.setTextVisible(True)
        self.update_progress.setStyleSheet(
            "QProgressBar { border: 1px solid #C9A25B; border-radius: 4px; background: #111827; color: #FEF3C7; height: 18px; text-align: center; }"
            "QProgressBar::chunk { background-color: #B45309; }"
        )
        self.update_progress.hide()
        layout.addWidget(self.update_progress)

        self.status_label = QLabel("Inicializando...")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general_tab(), "Principal")
        self.tabs.addTab(self._build_session_tab(), "Sesión y Defer")
        self.tabs.addTab(self._build_zones_tab(), "Avanzado")
        layout.addWidget(self.tabs)

        foot = QHBoxLayout()
        self.scan_now_btn = QPushButton(f"Escanear ({self.config.scan_hotkey.upper()})")
        self.scan_now_btn.setObjectName("primaryBtn")
        self.scan_now_btn.clicked.connect(self.trigger_grid_scan)
        foot.addWidget(self.scan_now_btn)

        clear_btn = QPushButton("Ocultar (ESC)")
        clear_btn.clicked.connect(self.overlay.clear_all)
        foot.addWidget(clear_btn)
        layout.addLayout(foot)

    def _build_general_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        econ_box = QGroupBox("Economía y Vista")
        econ_form = QFormLayout(econ_box)

        league_row = QHBoxLayout()
        self.league_combo = QComboBox()
        self.league_combo.addItem(self.config.league)
        self.league_combo.currentTextChanged.connect(self._on_settings_changed)
        league_row.addWidget(self.league_combo, 1)

        self.refresh_btn = QPushButton("↻ Precios")
        self.refresh_btn.setToolTip("Actualizar precios ahora")
        self.refresh_btn.clicked.connect(lambda: self.refresh_prices(force=True))
        league_row.addWidget(self.refresh_btn)
        econ_form.addRow("Liga:", league_row)

        self.quick_filter_combo = QComboBox()
        self.quick_filter_combo.addItem("Todo (≥ 0 Ex)", 0.0)
        self.quick_filter_combo.addItem("Sin basura (≥ 5 Ex)", 5.0)
        self.quick_filter_combo.addItem("Buenos (≥ 20 Ex)", 20.0)
        self.quick_filter_combo.addItem("Muy buenos (≥ 50 Ex)", 50.0)
        self.quick_filter_combo.addItem("Solo Divines (≥ 1 Div)", -1.0)
        self.quick_filter_combo.currentIndexChanged.connect(self._on_quick_filter_changed)
        econ_form.addRow("Filtro (F6):", self.quick_filter_combo)
        self._sync_filter_controls()

        self.badge_scale_combo = QComboBox()
        self.badge_scale_combo.addItem("Normal (compacto)", 1.0)
        self.badge_scale_combo.addItem("Grande (recomendado)", 1.22)
        self.badge_scale_combo.addItem("Extra Grande", 1.45)
        best_idx = 1
        for i in range(self.badge_scale_combo.count()):
            if abs(float(self.badge_scale_combo.itemData(i)) - self.config.badge_scale) < 0.08:
                best_idx = i
                break
        self.badge_scale_combo.setCurrentIndex(best_idx)
        self.badge_scale_combo.currentIndexChanged.connect(self._on_settings_changed)
        econ_form.addRow("Etiquetas:", self.badge_scale_combo)
        lay.addWidget(econ_box)

        auto_box = QGroupBox("Automático y Alertas")
        auto_lay = QVBoxLayout(auto_box)
        auto_lay.setSpacing(7)

        self.ritual_open_cb = QCheckBox("Auto-escanear Ritual y Expedición (al abrir y al hacer Reroll)")
        self.ritual_open_cb.setChecked(self.config.auto_scan_ritual_open)
        self.ritual_open_cb.stateChanged.connect(self._on_settings_changed)
        auto_lay.addWidget(self.ritual_open_cb)

        self.reroll_guard_cb = QCheckBox("Protección anti-Reroll y Defer Tracker (ítems ≥ 1 Divine)")
        self.reroll_guard_cb.setChecked(self.config.reroll_guard_enabled)
        self.reroll_guard_cb.stateChanged.connect(self._on_settings_changed)
        auto_lay.addWidget(self.reroll_guard_cb)

        snd_row = QHBoxLayout()
        self.divine_alert_cb = QCheckBox("Sonido suave (≥ 1 Div)")
        self.divine_alert_cb.setChecked(self.config.divine_alert_sound)
        self.divine_alert_cb.stateChanged.connect(self._on_settings_changed)
        snd_row.addWidget(self.divine_alert_cb)

        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(4, 40)
        self.volume_slider.setValue(int(round(self.config.divine_alert_volume * 100)))
        self.volume_slider.setMaximumWidth(86)
        self.volume_slider.setToolTip("Volumen del sonido suave")
        self.volume_slider.valueChanged.connect(self._on_volume_changed)
        snd_row.addWidget(self.volume_slider)

        test_snd_btn = QPushButton("♪")
        test_snd_btn.setMaximumWidth(34)
        test_snd_btn.setToolTip("Escuchar el sonido suave de alerta")
        test_snd_btn.clicked.connect(lambda: play_divine_chime(volume=self.config.divine_alert_volume))
        snd_row.addWidget(test_snd_btn)
        auto_lay.addLayout(snd_row)
        lay.addWidget(auto_box)

        hk_box = QGroupBox("Atajos")
        hk_row = QHBoxLayout(hk_box)
        hk_row.addWidget(QLabel("Escanear:"))
        self.scan_key_edit = QLineEdit(self.config.scan_hotkey)
        self.scan_key_edit.setMaximumWidth(64)
        self.scan_key_edit.editingFinished.connect(self._on_hotkeys_changed)
        hk_row.addWidget(self.scan_key_edit)

        hk_row.addSpacing(8)
        hk_row.addWidget(QLabel("Filtro:"))
        self.filter_key_edit = QLineEdit(self.config.filter_hotkey)
        self.filter_key_edit.setMaximumWidth(64)
        self.filter_key_edit.editingFinished.connect(self._on_hotkeys_changed)
        hk_row.addWidget(self.filter_key_edit)

        hk_row.addStretch(1)
        esc_lbl = QLabel("Ocultar: ESC")
        esc_lbl.setStyleSheet("color: #9CA3AF;")
        hk_row.addWidget(esc_lbl)
        lay.addWidget(hk_box)

        lay.addStretch(1)
        return w

    def _build_zones_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(8)

        toggles_box = QGroupBox("Zonas activas (detección automática en 1080p / 2K / 4K)")
        tlay = QVBoxLayout(toggles_box)
        self._zone_checkboxes: dict[str, QCheckBox] = {}
        for z in self.config.zones:
            cb = QCheckBox(f"{z.name} ({z.cols}×{z.rows})")
            cb.setChecked(z.enabled)
            cb.stateChanged.connect(self._on_zone_toggled)
            tlay.addWidget(cb)
            self._zone_checkboxes[z.name] = cb
        lay.addWidget(toggles_box)

        cal_box = QGroupBox("Calibración manual (solo si hace falta)")
        clay = QVBoxLayout(cal_box)

        r1 = QHBoxLayout()
        b1 = QPushButton("Ritual")
        b1.clicked.connect(lambda: self._start_calibrate_zone("Ritual Favours", 12, 10, "ritual"))
        r1.addWidget(b1)
        b_exp = QPushButton("Expedición")
        b_exp.clicked.connect(lambda: self._start_calibrate_zone("Expedition", 12, 11, "expedition"))
        r1.addWidget(b_exp)
        b2 = QPushButton("Inventario")
        b2.clicked.connect(lambda: self._start_calibrate_zone("Inventory", 12, 5, "inventory"))
        r1.addWidget(b2)
        b3 = QPushButton("Stash")
        b3.clicked.connect(lambda: self._start_calibrate_zone("Stash (12×12)", 12, 12, "stash"))
        r1.addWidget(b3)
        clay.addLayout(r1)

        b_reset = QPushButton("Restablecer zonas a tu resolución actual")
        b_reset.clicked.connect(self._reset_default_zones)
        clay.addWidget(b_reset)
        lay.addWidget(cal_box)

        adv_box = QGroupBox("Opciones avanzadas")
        adv_form = QFormLayout(adv_box)

        self.source_combo = QComboBox()
        self.source_combo.addItems(["poe.ninja", "poe2scout"])
        self.source_combo.setCurrentText(self.config.price_source)
        self.source_combo.currentTextChanged.connect(self._on_settings_changed)
        adv_form.addRow("Fuente:", self.source_combo)

        self.unit_combo = QComboBox()
        self.unit_combo.addItem("Automático (Exalted / Divine)", "auto")
        self.unit_combo.addItem("Solo Exalted", "exalted")
        self.unit_combo.addItem("Solo Divine", "divine")
        idx = self.unit_combo.findData(self.config.display_unit)
        if idx >= 0:
            self.unit_combo.setCurrentIndex(idx)
        self.unit_combo.currentIndexChanged.connect(self._on_settings_changed)
        adv_form.addRow("Moneda:", self.unit_combo)

        self.hold_checkbox = QCheckBox("Mantener pulsado F7 para ver (ocultar al soltar)")
        self.hold_checkbox.setChecked(self.config.hold_to_show)
        self.hold_checkbox.stateChanged.connect(self._on_hotkeys_changed)
        adv_form.addRow(self.hold_checkbox)

        self.poe_only_checkbox = QCheckBox("Solo activar atajos cuando PoE 2 esté en primer plano")
        self.poe_only_checkbox.setChecked(self.config.only_when_poe2_focused)
        self.poe_only_checkbox.stateChanged.connect(self._on_settings_changed)
        adv_form.addRow(self.poe_only_checkbox)

        lay.addWidget(adv_box)
        lay.addStretch(1)
        return w

    def _build_session_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        defer_box = QGroupBox("Recordatorio de Ítems Diferidos (Defer Tracker)")
        dlay = QVBoxLayout(defer_box)
        self.defer_list = QListWidget()
        self.defer_list.setMaximumHeight(125)
        dlay.addWidget(self.defer_list)
        drow = QHBoxLayout()
        bought_btn = QPushButton("Marcar comprado ✓")
        bought_btn.clicked.connect(self._mark_selected_defer_bought)
        drow.addWidget(bought_btn)
        clr_defer_btn = QPushButton("Limpiar pendientes")
        clr_defer_btn.clicked.connect(self._clear_pending_defers)
        drow.addWidget(clr_defer_btn)
        dlay.addLayout(drow)
        lay.addWidget(defer_box)
        self._refresh_defer_ui()

        self.session_stats_label = QLabel("Escaneos: 0 · Total visto: 0 ex · Ritmo: 0 ex/h · Mejor: —")
        self.session_stats_label.setObjectName("statusLabel")
        self.session_stats_label.setWordWrap(True)
        lay.addWidget(self.session_stats_label)

        self.session_list = QListWidget()
        lay.addWidget(self.session_list)

        row = QHBoxLayout()
        exp_btn = QPushButton("Exportar CSV")
        exp_btn.clicked.connect(self._export_session_csv)
        row.addWidget(exp_btn)

        clr_btn = QPushButton("Reiniciar sesión")
        clr_btn.clicked.connect(self._clear_session_history)
        row.addWidget(clr_btn)
        lay.addLayout(row)
        return w

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_tray_icon(), self)
        menu = QMenu()
        act_show = QAction("Mostrar panel", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_scan = QAction("Escanear pantalla", self)
        act_scan.triggered.connect(self.trigger_grid_scan)
        self._tray_mute_act = QAction("Silenciar sonido", self)
        self._tray_mute_act.setCheckable(True)
        self._tray_mute_act.setChecked(not self.config.divine_alert_sound)
        self._tray_mute_act.toggled.connect(self._on_tray_mute_toggled)
        act_refresh = QAction("Actualizar precios", self)
        act_refresh.triggered.connect(lambda: self.refresh_prices(force=True))
        act_update = QAction("Buscar actualizaciones de la app", self)
        act_update.triggered.connect(lambda: (self._restore_from_tray(), self.check_for_updates(manual=True)))
        act_quit = QAction("Salir", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addAction(act_scan)
        menu.addAction(self._tray_mute_act)
        menu.addAction(act_refresh)
        menu.addAction(act_update)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip(f"PoE 2 Price Overlay v{__version__}")
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._restore_from_tray()

    def _on_tray_mute_toggled(self, muted: bool) -> None:
        self.divine_alert_cb.blockSignals(True)
        self.divine_alert_cb.setChecked(not muted)
        self.divine_alert_cb.blockSignals(False)
        self.config.divine_alert_sound = not muted
        self.config.save()

    def _on_volume_changed(self, value: int) -> None:
        self.config.divine_alert_volume = max(0.04, min(0.45, value / 100.0))
        self.config.save()

    def _setup_timers(self) -> None:
        # Silent background price refresh timer (default every 30 min)
        self._price_refresh_timer = QTimer(self)
        self._price_refresh_timer.timeout.connect(lambda: self.refresh_prices(force=True))
        interval_ms = max(10, self.config.auto_refresh_minutes) * 60 * 1000
        self._price_refresh_timer.start(interval_ms)

        # Lightweight Ritual/Expedition watcher (~0.2ms idle ROI check every 1.1s)
        self._ritual_watcher = QTimer(self)
        self._ritual_watcher.timeout.connect(self._poll_ritual_reroll)
        self._ritual_watcher.start(1100)

    def _connect_hotkey_signals(self) -> None:
        self._sig_scan_press.connect(self._handle_scan_press)
        self._sig_scan_release.connect(self._handle_scan_release)
        self._sig_filter_press.connect(self._handle_filter_cycle)
        self._sig_hover_press.connect(self._handle_hover_press)
        self._sig_clear_press.connect(self._handle_clear_press)

    def _handle_clear_press(self) -> None:
        self._scan_req_id += 1
        self._scan_in_progress = False
        if self._ritual_was_open:
            self._ritual_manually_hidden = True
        self.overlay.clear_all()
        self.price_popup.hide()

    def _set_last_trade_url(self, url: str) -> None:
        if url:
            self._last_trade_url = url

    def _start_hotkeys(self) -> None:
        self.hotkeys = GlobalHotkeyManager(
            scan_key=self.config.scan_hotkey,
            hover_key=self.config.hover_hotkey,
            clear_key=self.config.clear_hotkey,
            hold_to_show=self.config.hold_to_show,
            on_scan_press=self._sig_scan_press.emit,
            on_scan_release=self._sig_scan_release.emit,
            on_hover_press=self._sig_hover_press.emit,
            on_clear_press=self._sig_clear_press.emit,
            filter_key=self.config.filter_hotkey,
            on_filter_press=self._sig_filter_press.emit,
        )
        try:
            self.hotkeys.start()
        except Exception as exc:
            self.status_label.setText(f"Aviso: no se pudieron registrar atajos globales ({exc})")

    def _sync_filter_controls(self) -> None:
        val = float(self.config.min_exalted_to_show)
        self.quick_filter_combo.blockSignals(True)
        matched = 0
        for i in range(self.quick_filter_combo.count()):
            data = self.quick_filter_combo.itemData(i)
            if data is not None and abs(float(data) - val) < 0.25:
                matched = i
                break
        self.quick_filter_combo.setCurrentIndex(matched)
        self.quick_filter_combo.blockSignals(False)

    def _on_quick_filter_changed(self) -> None:
        data = self.quick_filter_combo.currentData()
        if data is not None:
            self.config.min_exalted_to_show = float(data)
            self.config.save()
            if self.overlay.has_scan_results and self._last_scan_zones:
                self._apply_scan_display()

    def _on_settings_changed(self) -> None:
        new_league = self.league_combo.currentText()
        new_source = self.source_combo.currentText() if hasattr(self, "source_combo") else self.config.price_source
        league_or_source_changed = (new_league != self.config.league) or (new_source != self.config.price_source)

        self.config.league = new_league
        self.config.price_source = new_source
        if hasattr(self, "unit_combo"):
            self.config.display_unit = str(self.unit_combo.currentData() or "auto")
        self.config.badge_scale = float(self.badge_scale_combo.currentData() or 1.22)
        self.config.auto_detect_open_panels = True
        self.config.auto_scan_ritual_open = self.ritual_open_cb.isChecked()
        self.config.auto_scan_ritual_reroll = self.ritual_open_cb.isChecked()
        self.config.reroll_guard_enabled = self.reroll_guard_cb.isChecked()
        self.config.defer_tracker_enabled = self.reroll_guard_cb.isChecked()
        self.config.read_stack_sizes = True
        self.config.divine_alert_sound = self.divine_alert_cb.isChecked()
        if hasattr(self, "_tray_mute_act"):
            self._tray_mute_act.blockSignals(True)
            self._tray_mute_act.setChecked(not self.config.divine_alert_sound)
            self._tray_mute_act.blockSignals(False)
        self.config.highlight_best_pick = False
        if hasattr(self, "poe_only_checkbox"):
            self.config.only_when_poe2_focused = self.poe_only_checkbox.isChecked()
        self.config.save()

        self.overlay.update_settings(
            display_unit=self.config.display_unit,
            show_item_names=self.config.show_item_names,
            show_zone_totals=self.config.show_zone_totals,
            badge_opacity=self.config.badge_opacity,
            badge_scale=self.config.badge_scale,
        )
        if self.overlay.has_scan_results and self._last_scan_zones:
            self._apply_scan_display()
        if league_or_source_changed and self._loader is None:
            self.refresh_prices(force=False)

    def _on_zone_toggled(self) -> None:
        for z in self.config.zones:
            cb = self._zone_checkboxes.get(z.name)
            if cb is not None:
                z.enabled = cb.isChecked()
        self.config.save()

    def _on_hotkeys_changed(self) -> None:
        self.config.scan_hotkey = self.scan_key_edit.text().strip().lower() or "f7"
        self.config.filter_hotkey = self.filter_key_edit.text().strip().lower()
        self.scan_key_edit.setText(self.config.scan_hotkey)
        self.filter_key_edit.setText(self.config.filter_hotkey)
        if hasattr(self, "hold_checkbox"):
            self.config.hold_to_show = self.hold_checkbox.isChecked()
        self.config.save()
        self.scan_now_btn.setText(f"Escanear ({self.config.scan_hotkey.upper()})")
        self.hotkeys.update_keys(
            scan_key=self.config.scan_hotkey,
            hover_key=self.config.hover_hotkey,
            clear_key=self.config.clear_hotkey,
            hold_to_show=self.config.hold_to_show,
            filter_key=self.config.filter_hotkey,
        )

    def refresh_prices(self, force: bool = False) -> None:
        if self._loader is not None and self._loader.isRunning():
            return
        self.refresh_btn.setEnabled(False)
        self.status_label.setText("Actualizando precios e íconos de PoE 2...")
        self._loader = _PriceLoaderThread(
            client=self.client,
            trade_client=self.trade_client,
            league=self.config.league,
            source=self.config.price_source,
            force=force,
            ttl=self.config.cache_ttl_minutes,
        )
        self._loader.status.connect(self.status_label.setText)
        self._loader.finished_ok.connect(self._on_prices_loaded)
        self._loader.failed.connect(self._on_prices_failed)
        self._loader.start()

    def _on_prices_loaded(self, catalog: PriceCatalog, scanner: GridItemScanner, leagues: list[str]) -> None:
        self.catalog = catalog
        self.scanner = scanner
        self.currency_icons.load_from_catalog(catalog)
        self.overlay.set_divine_per_mirror(catalog.rates.divine_per_mirror)
        self._loader = None
        self.refresh_btn.setEnabled(True)
        self._refresh_defer_ui()

        self.league_combo.blockSignals(True)
        self.league_combo.clear()
        self.league_combo.addItems(leagues)
        idx = self.league_combo.findText(catalog.league)
        if idx >= 0:
            self.league_combo.setCurrentIndex(idx)
        self.league_combo.blockSignals(False)
        self.config.league = catalog.league
        self.config.save()

        f_hk = (self.config.filter_hotkey or "f6").upper()
        msg = (
            f"Listo ({catalog.rates.source}) · {catalog.league} · "
            f"{len(catalog.entries)} ítems · 1 Div = {catalog.rates.exalted_per_divine:.0f} Ex\n"
            f"Ritual: auto-escaneo · {self.config.scan_hotkey.upper()} manual · {f_hk} filtro rápido · ESC ocultar"
        )
        self.status_label.setText(msg)
        self.overlay.show_toast(f"PoE 2 Ritual Overlay listo · 1 Div = {catalog.rates.exalted_per_divine:.0f} Ex")

    def _on_prices_failed(self, err: str) -> None:
        self._loader = None
        self.refresh_btn.setEnabled(True)
        self.status_label.setText(f"Error cargando precios: {err}")

    def _zones_for_capture(self, ox: int, oy: int, cap_w: int, cap_h: int, zones: list[ScanZone]) -> list[ScanZone]:
        """Return zones mapped to the captured monitor (handles multi-monitor & mixed resolutions automatically)."""
        if ox == 0 and oy == 0 and cap_w == self.config.screen_w and cap_h == self.config.screen_h:
            return zones
        defaults_by_type = {z.zone_type: z for z in OverlayConfig.default_zones_for_resolution(cap_w, cap_h)}
        mapped: list[ScanZone] = []
        for z in zones:
            dz = defaults_by_type.get(z.zone_type)
            if dz is not None:
                mapped.append(
                    ScanZone(
                        name=z.name,
                        x=ox + dz.x,
                        y=oy + dz.y,
                        width=dz.width,
                        height=dz.height,
                        cols=z.cols,
                        rows=z.rows,
                        enabled=z.enabled,
                        zone_type=z.zone_type,
                    )
                )
            else:
                mapped.append(z)
        return mapped

    def _poll_ritual_reroll(self) -> None:
        """Ultra-lightweight (~0.2ms idle) watcher for Ritual Favours & Expedition: auto-open, auto-reroll, auto-hide."""
        if self.scanner is None or self._scan_in_progress:
            return
        auto_types = {"ritual", "expedition"}
        has_auto_active = bool(self._active_zone_types & auto_types)
        if not self.config.auto_scan_ritual_open and not (
            self.config.auto_scan_ritual_reroll and self.overlay.has_scan_results and has_auto_active
        ):
            return
        # Never waste CPU polling when PoE 2 isn't the active window (unless overlay is still displaying stale badges)
        poe_active = is_poe2_foreground()
        if not poe_active and not self.overlay.has_scan_results:
            return
        if self.config.only_when_poe2_focused and not poe_active:
            return

        watched_zones = [z for z in self.config.zones if z.enabled and z.zone_type in auto_types]
        if not watched_zones:
            return

        ox, oy, mon_w, mon_h = get_active_monitor_bounds()
        exp_enabled = any(z.zone_type == "expedition" for z in watched_zones)
        ritual_zones = [z for z in watched_zones if z.zone_type == "ritual"]

        open_refined: Optional[ScanZone] = None
        roi_bgr: Optional[np.ndarray] = None

        # 1. Check Expedition ('Runeshape Combinations' parchment book on far left, ~0.2ms)
        if exp_enabled:
            bx, by, bw, bh = expedition_book_rect(mon_w, mon_h)
            try:
                if self.overlay.has_scan_results:
                    with self.overlay.excluded_from_capture():
                        exp_roi = capture_region_bgr(ox + bx, oy + by, bw, bh)
                else:
                    exp_roi = capture_region_bgr(ox + bx, oy + by, bw, bh)
                if is_expedition_parchment_roi(exp_roi):
                    roi_bgr = exp_roi
                    open_refined = ScanZone(
                        name="Expedition",
                        x=0,
                        y=0,
                        width=bw,
                        height=bh,
                        cols=1,
                        rows=10,
                        enabled=True,
                        zone_type="expedition",
                    )
            except Exception:
                pass

        # 2. Check Ritual Favours (12x10 dark obsidian grid, ~0.2ms idle pre-check)
        if open_refined is None and ritual_zones:
            mapped_ritual = self._zones_for_capture(ox, oy, mon_w, mon_h, ritual_zones)
            rz = mapped_ritual[0]
            pad = max(24, int(round(rz.cell_width * 0.65)))
            cap_x0 = max(ox, rz.x - pad)
            cap_y0 = max(oy, rz.y - pad)
            cap_x1 = min(ox + mon_w, rz.x + rz.width + pad)
            cap_y1 = min(oy + mon_h, rz.y + rz.height + pad)
            cap_w = cap_x1 - cap_x0
            cap_h = cap_y1 - cap_y0
            if cap_w >= 100 and cap_h >= 100:
                try:
                    if self.overlay.has_scan_results:
                        with self.overlay.excluded_from_capture():
                            rit_roi = capture_region_bgr(cap_x0, cap_y0, cap_w, cap_h)
                    else:
                        rit_roi = capture_region_bgr(cap_x0, cap_y0, cap_w, cap_h)
                    if fast_roi_might_be_dark_panel(rit_roi):
                        local = ScanZone(
                            name=rz.name,
                            x=rz.x - cap_x0,
                            y=rz.y - cap_y0,
                            width=rz.width,
                            height=rz.height,
                            cols=rz.cols,
                            rows=rz.rows,
                            enabled=True,
                            zone_type=rz.zone_type,
                        )
                        refined = refine_zone_grid(rit_roi, local)
                        if is_panel_open(rit_roi, refined):
                            roi_bgr = rit_roi
                            open_refined = refined
                except Exception:
                    pass

        if open_refined is None or roi_bgr is None:
            self._ritual_was_open = False
            self._ritual_manually_hidden = False
            if self.overlay.has_scan_results and has_auto_active:
                self._ritual_closed_streak += 1
                if self._ritual_closed_streak >= 2:
                    self._last_ritual_sig = None
                    self._ritual_closed_streak = 0
                    if self._active_zone_types.issubset(auto_types):
                        self.overlay.clear_scan_results()
                        self._active_zone_types.clear()
            return

        self._ritual_closed_streak = 0
        sig = compute_zone_signature(roi_bgr, open_refined)

        # Case 1: Ritual or Expedition just opened -> auto-scan without pressing F7!
        if not self._ritual_was_open:
            self._ritual_was_open = True
            if self.config.auto_scan_ritual_open and not self._ritual_manually_hidden and not self.overlay.has_scan_results:
                self._last_ritual_sig = sig
                self.trigger_grid_scan(silent_empty=True)
                return

        # Case 2: Panel already showing -> auto-rescan on Reroll / Expedition combination change
        if (
            self.config.auto_scan_ritual_reroll
            and self.overlay.has_scan_results
            and has_auto_active
            and sig is not None
        ):
            change_thresh = 4.5 if open_refined.zone_type == "expedition" else 14.0
            if self._last_ritual_sig is not None:
                diff = float(np.abs(sig - self._last_ritual_sig).mean())
                if diff > change_thresh:
                    self._last_ritual_sig = sig
                    self.trigger_grid_scan(silent_empty=True)
            else:
                self._last_ritual_sig = sig

    def _handle_scan_press(self) -> None:
        if self.config.only_when_poe2_focused and not is_poe2_foreground():
            return
        if not self.config.hold_to_show and self.overlay.has_scan_results:
            self._scan_req_id += 1
            self._scan_in_progress = False
            self._ritual_manually_hidden = True
            self.overlay.clear_scan_results()
            self._last_ritual_sig = None
            self._active_zone_types.clear()
            return
        self._ritual_manually_hidden = False
        self.trigger_grid_scan()

    def _handle_scan_release(self) -> None:
        if self.config.hold_to_show:
            self._scan_req_id += 1
            self._scan_in_progress = False
            self.overlay.clear_scan_results()
            self._last_ritual_sig = None
            self._active_zone_types.clear()

    def trigger_grid_scan(self, silent_empty: bool = False) -> None:
        if self.scanner is None:
            self.overlay.show_toast("Cargando base de precios, espera un momento...")
            return

        try:
            with self.overlay.excluded_from_capture():
                screen_bgr, ox, oy = capture_screen_bgr()
        except Exception as exc:
            self.status_label.setText(f"Error capturando pantalla: {exc}")
            return

        cap_h, cap_w = screen_bgr.shape[:2]
        self.overlay.sync_to_screen_rect(ox, oy, cap_w, cap_h)

        self._scan_req_id += 1
        req_id = self._scan_req_id
        self._scan_in_progress = True
        if not silent_empty:
            self.overlay.show_toast("Escaneando...", duration_ms=4000)

        enabled_zones = self._zones_for_capture(
            ox, oy, cap_w, cap_h, [z for z in self.config.zones if z.enabled]
        )
        self._scan_threads = [t for t in self._scan_threads if t.isRunning()]
        worker = _GridScanThread(
            req_id=req_id,
            scanner=self.scanner,
            screen_bgr=screen_bgr,
            ox=ox,
            oy=oy,
            zones=enabled_zones,
            match_threshold=self.config.match_threshold,
            min_exalted=0.0,
            check_open=self.config.auto_detect_open_panels,
            read_stacks=self.config.read_stack_sizes,
            silent_empty=silent_empty,
        )
        worker.finished_scan.connect(self._on_grid_scan_finished)
        self._scan_threads.append(worker)
        worker.start()

    def _effective_min_exalted(self) -> float:
        val = float(self.config.min_exalted_to_show)
        if val < 0.0:
            # Dynamic ">= 1 Divine" quick-filter preset
            return float(self.catalog.rates.exalted_per_divine) if self.catalog else 300.0
        return val

    def _current_filter_label(self) -> str:
        hk = (self.config.filter_hotkey or "f6").upper()
        val = float(self.config.min_exalted_to_show)
        if val < 0.0:
            return f"≥ 1 Div ({hk})"
        if val <= 0.0:
            return f"Todo ({hk})"
        return f"≥ {val:.0f} Ex ({hk})"

    def _handle_filter_cycle(self) -> None:
        if self.config.only_when_poe2_focused and not is_poe2_foreground():
            return
        presets = [0.0, 5.0, 20.0, -1.0]
        cur = float(self.config.min_exalted_to_show)
        next_idx = 0
        for i, p in enumerate(presets):
            if abs(cur - p) < 0.5:
                next_idx = (i + 1) % len(presets)
                break
        new_val = presets[next_idx]
        self.config.min_exalted_to_show = new_val
        self.config.save()
        self._sync_filter_controls()

        if self.overlay.has_scan_results and self._last_scan_zones:
            self._apply_scan_display()
        else:
            self.overlay.show_toast(f"Filtro Ritual: {self._current_filter_label()}", duration_ms=1600)

    def _apply_scan_display(self) -> None:
        if not self._last_scan_zones:
            return
        min_ex = self._effective_min_exalted()
        visible = [
            d
            for d in self._last_scan_raw_detections
            if d.zone_name == "Expedition" or d.total_exalted >= min_ex
        ]
        hidden_count = max(0, len(self._last_scan_raw_detections) - len(visible))

        reroll_guard_item: Optional[DetectedItem] = None
        if self.config.reroll_guard_enabled and "ritual" in self._active_zone_types:
            ritual_names = {z.name for z in self._last_scan_zones if z.zone_type == "ritual"}
            ritual_dets = [d for d in self._last_scan_raw_detections if d.zone_name in ritual_names]
            jackpots = find_divine_jackpots(ritual_dets, self.config.divine_alert_threshold)
            if jackpots:
                reroll_guard_item = jackpots[0]

        defer_pending = self._last_defer_pending if self.config.defer_tracker_enabled else []
        defer_returned = self._last_defer_returned if self.config.defer_tracker_enabled else []

        self.overlay.set_scan_results(
            self._last_scan_zones,
            visible,
            reroll_guard_item=reroll_guard_item,
            defer_pending=defer_pending,
            defer_returned=defer_returned,
            filter_label=self._current_filter_label(),
            hidden_count=hidden_count,
        )

    def _on_grid_scan_finished(
        self,
        req_id: int,
        refined_zones: list[ScanZone],
        all_detections: list[DetectedItem],
        active_types: set[str],
        ritual_sig: object,
        elapsed_ms: float,
        silent_empty: bool,
    ) -> None:
        if req_id != self._scan_req_id:
            return
        self._scan_in_progress = False
        if ritual_sig is not None:
            self._last_ritual_sig = ritual_sig
            self._ritual_closed_streak = 0

        self._active_zone_types = active_types

        if all_detections:
            self._last_scan_zones = list(refined_zones)
            self._last_scan_raw_detections = list(all_detections)

            by_zone: dict[str, list[DetectedItem]] = {}
            for d in all_detections:
                by_zone.setdefault(d.zone_name, []).append(d)
            for rz in refined_zones:
                dets = by_zone.get(rz.name, [])
                if dets:
                    rec = self.tracker.record_scan(rz.name, dets)
                    if rec is not None:
                        self._refresh_session_ui()

            if self.config.defer_tracker_enabled and "ritual" in active_types:
                ritual_names = {z.name for z in refined_zones if z.zone_type == "ritual"}
                ritual_dets = [d for d in all_detections if d.zone_name in ritual_names]
                pending, returned = self.defer_tracker.observe_ritual_scan(
                    ritual_dets,
                    min_track_exalted=self.config.defer_min_exalted,
                    divine_threshold=self.config.divine_alert_threshold,
                )
                self._last_defer_pending = pending
                self._last_defer_returned = returned
                self._refresh_defer_ui()
            else:
                self._last_defer_pending = []
                self._last_defer_returned = []

            self._apply_scan_display()
            self.status_label.setText(
                f"Escaneo completado ({elapsed_ms:.0f} ms): {len(all_detections)} ítems · {self._current_filter_label()}"
            )
            jackpots = find_divine_jackpots(all_detections, self.config.divine_alert_threshold)
            if jackpots and self.config.divine_alert_sound:
                jp_set = frozenset(f"{d.zone_name}:{d.entry.name}" for d in jackpots)
                now = time.monotonic()
                is_same_recent = (jp_set == self._last_alerted_jackpot_set) and (
                    (now - self._last_alerted_jackpot_at) < 45.0
                )
                if not is_same_recent:
                    self._last_alerted_jackpot_set = jp_set
                    self._last_alerted_jackpot_at = now
                    play_divine_chime(volume=self.config.divine_alert_volume)
        else:
            self._last_scan_zones = []
            self._last_scan_raw_detections = []
            self.overlay.clear_scan_results()
            self._active_zone_types.clear()
            if not silent_empty:
                tpl_cnt = self.scanner.template_count if self.scanner is not None else 0
                if tpl_cnt == 0:
                    msg = "Sin íconos cargados — pulsa 'Actualizar precios ahora'"
                else:
                    msg = f"No se detectaron ítems en Ritual / Expedición ({elapsed_ms:.0f} ms)"
                self.status_label.setText(msg)
                self.overlay.show_toast(msg)

    def _on_clipboard_changed(self) -> None:
        """Instantly price any PoE 2 item copied directly with Ctrl+C in-game (works even if PoE 2 runs as Admin)."""
        if not (self.config.auto_price_on_ctrl_c or is_native_ctrl_c(self.config.hover_hotkey)) or self.catalog is None:
            return
        if time.monotonic() < self._suppress_clipboard_until:
            return
        if self.config.only_when_poe2_focused and not is_poe2_foreground():
            return
        cb = QApplication.clipboard()
        if cb is None:
            return
        raw = cb.text()
        if not raw or raw == SENTINEL_TEXT:
            return
        if "Rarity:" not in raw and "Rareza:" not in raw:
            return
        cx, cy = get_cursor_pos()
        self._price_and_show_hover_text(raw, cx, cy)

    def _handle_hover_press(self) -> None:
        if self.config.only_when_poe2_focused and not is_poe2_foreground():
            return
        if self.catalog is None:
            self.overlay.show_toast("Cargando catálogo de precios...")
            return

        cx, cy = get_cursor_pos()
        self._suppress_clipboard_until = time.monotonic() + 0.85
        raw = trigger_copy_and_read_clipboard()
        if not raw:
            self.overlay.show_toast(
                f"No se copió el ítem con {self.config.hover_hotkey.upper()} — prueba pulsar Ctrl+C directo sobre el ítem"
            )
            return

        self._price_and_show_hover_text(raw, cx, cy)

    def _price_and_show_hover_text(self, raw: str, cx: int, cy: int) -> None:
        if self.catalog is None:
            return
        parsed = parse_poe2_clipboard(raw)
        if parsed is None:
            self.overlay.show_toast("El portapapeles no contiene un ítem válido de PoE 2")
            return

        # Open interactive Exiled-Exchange-2-style checkbox popup for Uniques, Rares, and Magic items
        if (
            self.config.interactive_price_check
            and self.config.live_trade_for_rares
            and parsed.locale == "en"
            and parsed.rarity in {"Unique", "Rare", "Magic"}
        ):
            self.overlay.clear_hover_result()
            base_floor_ex: Optional[float] = None
            base_floor_div: Optional[float] = None
            if parsed.rarity == "Unique":
                base_entry = self.catalog.lookup_by_name(
                    name=parsed.name,
                    base_type=parsed.base_type,
                    corrupted=True if parsed.corrupted else None,
                )
                if base_entry is not None:
                    base_floor_ex = base_entry.exalted_value
                    base_floor_div = base_entry.divine_value
            self.price_popup.open_for_item(
                item=parsed,
                league=self.catalog.league,
                rates=self.catalog.rates,
                screen_x=cx,
                screen_y=cy,
                display_unit=self.config.display_unit,
                base_floor_ex=base_floor_ex,
                base_floor_div=base_floor_div,
            )
            self.status_label.setText(f"Price Check interactivo: {parsed.display_name}")
            return

        needs_live_trade = (
            self.config.live_trade_for_rares
            and parsed.locale == "en"
            and parsed.rarity in {"Unique", "Rare"}
        )

        self._hover_req_id += 1
        req_id = self._hover_req_id

        if not needs_live_trade:
            res: Optional[ClipboardPriceResult] = price_clipboard_item(
                raw_text=raw,
                catalog=self.catalog,
                screen_x=cx,
                screen_y=cy,
                display_unit=self.config.display_unit,
                trade_client=self.trade_client,
                use_live_trade=False,
            )
            if res is not None:
                self._apply_hover_result(res)
            return

        # Show instant non-blocking loading card while querying live official PoE 2 Trade2
        preview_tags: list[str] = []
        for sk_name, sk_lvl in parsed.granted_skills[:2]:
            preview_tags.append(f"Lv{sk_lvl}+ {sk_name}" if sk_lvl > 0 else sk_name)
        if parsed.sockets >= 2:
            preview_tags.append(f"{parsed.sockets} Sockets")
        if parsed.corrupted:
            preview_tags.append("Corrupted")

        loading_card = ClipboardPriceResult(
            item=parsed,
            screen_x=cx,
            screen_y=cy,
            price_label="Consultando PoE 2 Trade...",
            tier="mid",
            source="PoE 2 Trade Oficial",
            notes=["Buscando ofertas exactas en el mercado en vivo..."],
            filter_tags=preview_tags,
            is_loading=True,
        )
        self.overlay.set_hover_result(loading_card, auto_hide_ms=10000)

        # Clean up finished worker threads
        self._hover_threads = [t for t in self._hover_threads if t.isRunning()]
        worker = _HoverPriceThread(
            req_id=req_id,
            raw_text=raw,
            catalog=self.catalog,
            cx=cx,
            cy=cy,
            display_unit=self.config.display_unit,
            trade_client=self.trade_client,
            use_live_trade=True,
        )
        worker.finished_quote.connect(self._on_hover_quote_ready)
        self._hover_threads.append(worker)
        worker.start()

    def _on_hover_quote_ready(self, req_id: int, res: Optional[ClipboardPriceResult]) -> None:
        if req_id != self._hover_req_id:
            return
        if res is None:
            self.overlay.clear_hover_result()
            return
        self._apply_hover_result(res)

    def _apply_hover_result(self, res: ClipboardPriceResult) -> None:
        self._last_trade_url = res.trade_url
        self.overlay.set_hover_result(res, auto_hide_ms=11000)
        self.status_label.setText(f"Hover: {res.item.display_name} -> {res.price_label}")

    def _start_calibrate_zone(self, name: str, cols: int, rows: int, zone_type: str) -> None:
        self.overlay.clear_all()
        self._pending_zone_type = zone_type
        self._zone_dialog = ZoneSelectorDialog(name, cols=cols, rows=rows)
        self._zone_dialog.zone_selected.connect(self._on_zone_calibrated)
        self._zone_dialog.show()

    def _on_zone_calibrated(self, new_zone: ScanZone) -> None:
        new_zone.zone_type = getattr(self, "_pending_zone_type", "generic")
        updated = False
        for i, z in enumerate(self.config.zones):
            if z.name == new_zone.name:
                self.config.zones[i] = new_zone
                updated = True
                break
        if not updated:
            self.config.zones.append(new_zone)
        self.config.save()
        cb = self._zone_checkboxes.get(new_zone.name)
        if cb is not None:
            cb.setChecked(True)
            cb.setText(
                f"{new_zone.name} ({new_zone.cols}×{new_zone.rows}) — "
                f"({new_zone.x}, {new_zone.y}) {new_zone.width}×{new_zone.height}"
            )
        self.overlay.show_toast(f"Zona '{new_zone.name}' calibrada ({new_zone.width}×{new_zone.height})")

    def _reset_default_zones(self) -> None:
        w, h = get_primary_screen_size()
        self.config.screen_w = w
        self.config.screen_h = h
        self.config.zones = OverlayConfig.default_zones_for_resolution(w, h)
        self.config.save()
        for z in self.config.zones:
            cb = self._zone_checkboxes.get(z.name)
            if cb is not None:
                cb.blockSignals(True)
                cb.setChecked(z.enabled)
                cb.setText(f"{z.name} ({z.cols}×{z.rows}) — ({z.x}, {z.y}) {z.width}×{z.height}")
                cb.blockSignals(False)
        self.overlay.show_toast(f"Zonas restablecidas para {w}×{h}")

    def _refresh_session_ui(self) -> None:
        s = self.tracker.summary()
        self.session_stats_label.setText(
            f"Escaneos: {s['scans']} · Total: {s['total_exalted']:.0f} ex ({s['total_divine']:.2f}d) · "
            f"Ritmo: {s['exalted_per_hour']:.0f} ex/h · Mejor: {s['best_item_name']} ({s['best_item_exalted']:.0f} ex)"
        )
        self.session_list.clear()
        for rec in reversed(self.tracker.records[-40:]):
            ts = time.strftime("%H:%M:%S", time.localtime(rec.timestamp))
            self.session_list.addItem(
                f"[{ts}] {rec.zone_name} · {rec.item_count} ítems · {rec.total_exalted:.0f} ex "
                f"(Top: {rec.best_item_name})"
            )

    def _refresh_defer_ui(self) -> None:
        if not hasattr(self, "defer_list"):
            return
        self.defer_list.clear()
        pending = self.defer_tracker.pending_items()
        if not pending:
            self.defer_list.addItem("Sin ítems pendientes — se registran solos al ver ítems ≥ 50 Ex / ≥ 1 Div en Ritual.")
            return
        mir_rate = self.catalog.rates.divine_per_mirror if self.catalog else 1500.0
        for it in pending:
            amt, cur_key, _ = format_price_parts(
                it.exalted_value, it.divine_value, self.config.display_unit, mir_rate, round_whole=True
            )
            unit = "Mir" if cur_key == "mirror" else ("Div" if cur_key == "divine" else "Ex")
            seen_txt = f" · Visto ×{it.times_seen}" if it.times_seen > 1 else ""
            self.defer_list.addItem(f"{it.name} — {amt} {unit}{seen_txt}")

    def _mark_selected_defer_bought(self) -> None:
        row = self.defer_list.currentRow()
        pending = self.defer_tracker.pending_items()
        if 0 <= row < len(pending):
            name = pending[row].name
            self.defer_tracker.mark_bought(name)
            self._last_defer_pending = [it for it in self._last_defer_pending if it.name != name]
            self._last_defer_returned = [it for it in self._last_defer_returned if it.name != name]
            self._refresh_defer_ui()
            if self.overlay.has_scan_results:
                self._apply_scan_display()
            self.overlay.show_toast(f"Marcado comprado: {name}")

    def _clear_pending_defers(self) -> None:
        self.defer_tracker.clear_pending()
        self._last_defer_pending = []
        self._last_defer_returned = []
        self._refresh_defer_ui()
        if self.overlay.has_scan_results:
            self._apply_scan_display()
        self.overlay.show_toast("Lista de Defer pendientes limpiada")

    def _export_session_csv(self) -> None:
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar historial de sesión",
            str(Path.home() / "poe2_session_loot.csv"),
            "CSV (*.csv)",
        )
        if path_str:
            self.tracker.export_csv(Path(path_str))
            self.overlay.show_toast("Historial exportado a CSV")

    def _clear_session_history(self) -> None:
        self.tracker.clear_session()
        self._refresh_session_ui()

    def _open_trade_site(self) -> None:
        url = self._last_trade_url or f"https://www.pathofexile.com/trade2/search/poe2/{self.config.league}"
        webbrowser.open(url)

    def check_for_updates(self, manual: bool = True) -> None:
        if self._update_checker is not None and self._update_checker.isRunning():
            return
        self._manual_update_check = manual
        if manual:
            self.check_update_btn.setEnabled(False)
            self.check_update_btn.setText("Buscando...")
        self._update_checker = _UpdateCheckThread()
        self._update_checker.checked.connect(self._on_update_checked)
        self._update_checker.failed.connect(self._on_update_check_failed)
        self._update_checker.start()

    def _on_update_checked(self, info: UpdateInfo) -> None:
        self._update_checker = None
        self.check_update_btn.setEnabled(True)
        self.check_update_btn.setText("Buscar actualización")

        if info.is_update_available:
            self._pending_update = info
            size_mb = info.installer_size_bytes / (1024 * 1024) if info.installer_size_bytes else 0.0
            size_txt = f" ({size_mb:.0f} MB)" if size_mb > 0 else ""
            self.update_banner_label.setText(f"Nueva versión v{info.latest_version} disponible{size_txt}")
            self.update_banner.show()
            self.overlay.show_toast(f"Actualización disponible: v{info.latest_version} (abre el panel para actualizar)")
            if self._manual_update_check:
                reply = QMessageBox.question(
                    self,
                    "Actualización disponible",
                    f"Hay una nueva versión disponible: v{info.latest_version} (actual: v{info.current_version}).\n\n"
                    f"¿Quieres descargar e instalarla automáticamente ahora? La app se reiniciará sola al terminar.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self._start_update_download()
        elif self._manual_update_check:
            self.status_label.setText(f"Ya tienes la última versión instalada (v{info.current_version}).")
            QMessageBox.information(
                self,
                "Sin actualizaciones",
                f"Ya estás usando la versión más reciente (v{info.current_version}).",
            )

    def _on_update_check_failed(self, err: str) -> None:
        self._update_checker = None
        self.check_update_btn.setEnabled(True)
        self.check_update_btn.setText("Buscar actualización")
        if self._manual_update_check:
            self.status_label.setText(f"No se pudo comprobar actualizaciones: {err}")

    def _start_update_download(self) -> None:
        if self._pending_update is None:
            self.check_for_updates(manual=True)
            return
        if self._update_downloader is not None and self._update_downloader.isRunning():
            return

        if not self._pending_update.installer_url and not self._pending_update.source_zip_url:
            webbrowser.open(self._pending_update.release_url)
            return

        self.install_update_btn.setEnabled(False)
        self.check_update_btn.setEnabled(False)
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.setFormat(f"Descargando v{self._pending_update.latest_version}... 0%")
        self.update_progress.show()
        self.status_label.setText(f"Descargando instalador v{self._pending_update.latest_version}...")

        self._update_downloader = _UpdateDownloadThread(self._pending_update)
        self._update_downloader.progress.connect(self._on_update_progress)
        self._update_downloader.downloaded.connect(self._on_update_downloaded)
        self._update_downloader.failed.connect(self._on_update_download_failed)
        self._update_downloader.start()

    def _on_update_progress(self, downloaded: int, total: int) -> None:
        if total > 0:
            pct = min(100, int((downloaded * 100) / total))
            self.update_progress.setValue(pct)
            dl_mb = downloaded / (1024 * 1024)
            tot_mb = total / (1024 * 1024)
            self.update_progress.setFormat(f"Descargando... {pct}% ({dl_mb:.1f} / {tot_mb:.1f} MB)")
        else:
            dl_mb = downloaded / (1024 * 1024)
            self.update_progress.setFormat(f"Descargando... {dl_mb:.1f} MB")

    def _on_update_downloaded(self, installer_path: str) -> None:
        self._update_downloader = None
        self.update_progress.setValue(100)
        self.update_progress.setFormat("Instalando actualización y reiniciando...")
        self.status_label.setText("Instalando actualización en silencio... La app se abrirá sola en segundos.")
        QApplication.processEvents()
        try:
            launch_silent_installer(Path(installer_path))
            self._quit_app()
            QApplication.quit()
        except Exception as exc:
            self._on_update_download_failed(str(exc))

    def _on_update_download_failed(self, err: str) -> None:
        self._update_downloader = None
        self.install_update_btn.setEnabled(True)
        self.check_update_btn.setEnabled(True)
        self.update_progress.hide()
        self.status_label.setText(f"Error al actualizar: {err}")
        if self._pending_update and self._pending_update.release_url:
            reply = QMessageBox.warning(
                self,
                "Error en actualización automática",
                f"No se pudo completar la actualización automática:\n{err}\n\n¿Abrir la página de descarga en el navegador?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                webbrowser.open(self._pending_update.release_url)

    def _quit_app(self) -> None:
        self._force_quit = True
        self._ritual_watcher.stop()
        self._price_refresh_timer.stop()
        self.hotkeys.stop()
        self.price_popup.close()
        self.overlay.close()
        self.tray.hide()
        self.close()
        QApplication.quit()

    def closeEvent(self, event) -> None:
        if not self._force_quit and self.tray.isVisible():
            event.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage(
                    "PoE 2 Price Overlay",
                    "Sigue activo en la bandeja del sistema (clic derecho → Salir).",
                    QSystemTrayIcon.MessageIcon.Information,
                    2800,
                )
            return
        self._ritual_watcher.stop()
        self._price_refresh_timer.stop()
        self.hotkeys.stop()
        self.price_popup.close()
        self.overlay.close()
        self.tray.hide()
        super().closeEvent(event)
