"""Compact PoE-themed 3-tab desktop control panel, Ritual reroll watcher, and loot tracker UI."""

from __future__ import annotations

import logging
import time
import webbrowser
from pathlib import Path
from typing import Optional

import numpy as np
from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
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
    QPushButton,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..alerts import find_divine_jackpots, play_divine_chime
from ..clipboard_parser import price_clipboard_item
from ..config import OverlayConfig
from ..grid_detector import compute_zone_signature, is_panel_open
from ..hotkeys import GlobalHotkeyManager, trigger_copy_and_read_clipboard
from ..models import ClipboardPriceResult, DetectedItem, ScanZone, format_price
from ..pricing import PriceCatalog, PricingClient
from ..scanner import GridItemScanner
from ..screen_capture import capture_screen_bgr, get_cursor_pos, get_primary_screen_size, is_poe2_foreground
from ..session_tracker import SessionLootTracker
from ..trade_api import PoE2TradeClient
from .overlay_window import PriceOverlayWindow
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

    def __init__(self, client: PricingClient, league: str, source: str, force: bool, ttl: int) -> None:
        super().__init__()
        self.client = client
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
            self.status.emit("Indexando plantillas visuales de íconos...")
            scanner = GridItemScanner(catalog, min_catalog_exalted=0.0)
            self.finished_ok.emit(catalog, scanner, leagues)
        except Exception as exc:
            logger.exception("Price loader failed")
            self.failed.emit(str(exc))


class ControlPanelWindow(QMainWindow):
    """Main v2 control window coordinating hotkeys, CV scanner, Trade2 live hover, Ritual watcher, and loot tracker."""

    _sig_scan_press = pyqtSignal()
    _sig_scan_release = pyqtSignal()
    _sig_hover_press = pyqtSignal()
    _sig_clear_press = pyqtSignal()

    def __init__(self, config: OverlayConfig) -> None:
        super().__init__()
        self.config = config
        self.client = PricingClient()
        self.trade_client = PoE2TradeClient()
        self.tracker = SessionLootTracker()
        self.catalog: Optional[PriceCatalog] = None
        self.scanner: Optional[GridItemScanner] = None
        self._loader: Optional[_PriceLoaderThread] = None
        self._zone_dialog: Optional[ZoneSelectorDialog] = None
        self._last_trade_url: str = ""
        self._last_ritual_sig: Optional[np.ndarray] = None
        self._last_alerted_jackpot: str = ""

        self.overlay = PriceOverlayWindow(
            display_unit=config.display_unit,
            show_item_names=config.show_item_names,
            show_zone_totals=config.show_zone_totals,
            badge_opacity=config.badge_opacity,
        )

        self.setWindowTitle("PoE 2 Price Overlay v2 — Ritual / Inventario / Stash / Trade2")
        self.setWindowIcon(_make_tray_icon())
        self.setMinimumWidth(500)
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_ui()
        self._setup_tray()
        self._connect_hotkey_signals()
        self._start_hotkeys()
        self._setup_timers()
        self.refresh_prices(force=False)

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setSpacing(9)

        title = QLabel("Path of Exile 2 — Overlay de Precios v2")
        title.setStyleSheet("font-size: 15px; font-weight: 700; color: #F3D287;")
        layout.addWidget(title)

        self.status_label = QLabel("Inicializando...")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general_tab(), "General y Atajos")
        self.tabs.addTab(self._build_zones_tab(), "Zonas y Stash")
        self.tabs.addTab(self._build_session_tab(), "Historial de Sesión")
        layout.addWidget(self.tabs)

        foot = QHBoxLayout()
        self.scan_now_btn = QPushButton(f"Escanear ahora ({self.config.scan_hotkey.upper()})")
        self.scan_now_btn.setObjectName("primaryBtn")
        self.scan_now_btn.clicked.connect(self.trigger_grid_scan)
        foot.addWidget(self.scan_now_btn)

        clear_btn = QPushButton("Ocultar (ESC)")
        clear_btn.clicked.connect(self.overlay.clear_all)
        foot.addWidget(clear_btn)

        trade_btn = QPushButton("Abrir PoE 2 Trade")
        trade_btn.clicked.connect(self._open_trade_site)
        foot.addWidget(trade_btn)
        layout.addLayout(foot)

    def _build_general_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        econ_box = QGroupBox("Economía en vivo")
        econ_form = QFormLayout(econ_box)

        self.league_combo = QComboBox()
        self.league_combo.addItem(self.config.league)
        self.league_combo.currentTextChanged.connect(self._on_settings_changed)
        econ_form.addRow("Liga:", self.league_combo)

        self.source_combo = QComboBox()
        self.source_combo.addItems(["poe.ninja", "poe2scout"])
        self.source_combo.setCurrentText(self.config.price_source)
        self.source_combo.currentTextChanged.connect(self._on_settings_changed)
        econ_form.addRow("Fuente:", self.source_combo)

        self.unit_combo = QComboBox()
        self.unit_combo.addItem("Automático (Exalted / Divine)", "auto")
        self.unit_combo.addItem("Solo Exalted", "exalted")
        self.unit_combo.addItem("Solo Divine", "divine")
        idx = self.unit_combo.findData(self.config.display_unit)
        if idx >= 0:
            self.unit_combo.setCurrentIndex(idx)
        self.unit_combo.currentIndexChanged.connect(self._on_settings_changed)
        econ_form.addRow("Moneda:", self.unit_combo)

        self.min_ex_spin = QDoubleSpinBox()
        self.min_ex_spin.setRange(0.0, 10000.0)
        self.min_ex_spin.setSingleStep(1.0)
        self.min_ex_spin.setSuffix(" ex")
        self.min_ex_spin.setValue(self.config.min_exalted_to_show)
        self.min_ex_spin.valueChanged.connect(self._on_settings_changed)
        econ_form.addRow("Precio mínimo:", self.min_ex_spin)

        self.refresh_btn = QPushButton("Actualizar precios ahora")
        self.refresh_btn.clicked.connect(lambda: self.refresh_prices(force=True))
        econ_form.addRow(self.refresh_btn)
        lay.addWidget(econ_box)

        hk_box = QGroupBox("Atajos y Funciones Inteligentes")
        hk_form = QFormLayout(hk_box)

        self.scan_key_edit = QLineEdit(self.config.scan_hotkey)
        self.scan_key_edit.editingFinished.connect(self._on_hotkeys_changed)
        hk_form.addRow("Escanear cuadrícula:", self.scan_key_edit)

        self.hover_key_edit = QLineEdit(self.config.hover_hotkey)
        self.hover_key_edit.editingFinished.connect(self._on_hotkeys_changed)
        hk_form.addRow("Hover ítem (Ctrl+C EN/ES):", self.hover_key_edit)

        self.hold_checkbox = QCheckBox("Mantener pulsado para ver (ocultar al soltar)")
        self.hold_checkbox.setChecked(self.config.hold_to_show)
        self.hold_checkbox.stateChanged.connect(self._on_hotkeys_changed)
        hk_form.addRow(self.hold_checkbox)

        self.auto_panel_cb = QCheckBox("Auto-detectar paneles abiertos (ignora zonas cerradas)")
        self.auto_panel_cb.setChecked(self.config.auto_detect_open_panels)
        self.auto_panel_cb.stateChanged.connect(self._on_settings_changed)
        hk_form.addRow(self.auto_panel_cb)

        self.ritual_reroll_cb = QCheckBox("Auto-reescanear al rerollear Ritual Favours")
        self.ritual_reroll_cb.setChecked(self.config.auto_scan_ritual_reroll)
        self.ritual_reroll_cb.stateChanged.connect(self._on_settings_changed)
        hk_form.addRow(self.ritual_reroll_cb)

        self.stacks_cb = QCheckBox("Leer tamaños de stack automáticamente (×20, ×10...)")
        self.stacks_cb.setChecked(self.config.read_stack_sizes)
        self.stacks_cb.stateChanged.connect(self._on_settings_changed)
        hk_form.addRow(self.stacks_cb)

        self.live_trade_cb = QCheckBox("Búsqueda en vivo en PoE 2 Trade para ítems Raros (F8)")
        self.live_trade_cb.setChecked(self.config.live_trade_for_rares)
        self.live_trade_cb.stateChanged.connect(self._on_settings_changed)
        hk_form.addRow(self.live_trade_cb)

        self.divine_alert_cb = QCheckBox("Alerta sonora y banner para ítems ≥ 1 Divine + marca ★ TOP")
        self.divine_alert_cb.setChecked(self.config.divine_alert_sound)
        self.divine_alert_cb.stateChanged.connect(self._on_settings_changed)
        hk_form.addRow(self.divine_alert_cb)

        self.poe_only_checkbox = QCheckBox("Solo activar atajos cuando PoE 2 esté en primer plano")
        self.poe_only_checkbox.setChecked(self.config.only_when_poe2_focused)
        self.poe_only_checkbox.stateChanged.connect(self._on_settings_changed)
        hk_form.addRow(self.poe_only_checkbox)

        lay.addWidget(hk_box)
        return w

    def _build_zones_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        info = QLabel(
            "Activa las zonas que quieras escanear. Con la auto-detección activa, "
            "las ventanas cerradas se omiten automáticamente sin consumir tiempo."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #9CA3AF;")
        lay.addWidget(info)

        toggles_box = QGroupBox("Zonas activas")
        tlay = QVBoxLayout(toggles_box)
        self._zone_checkboxes: dict[str, QCheckBox] = {}
        for z in self.config.zones:
            cb = QCheckBox(f"{z.name} ({z.cols}×{z.rows}) — ({z.x}, {z.y}) {z.width}×{z.height}")
            cb.setChecked(z.enabled)
            cb.stateChanged.connect(self._on_zone_toggled)
            tlay.addWidget(cb)
            self._zone_checkboxes[z.name] = cb
        lay.addWidget(toggles_box)

        cal_box = QGroupBox("Calibrar arrastrando sobre PoE 2")
        clay = QVBoxLayout(cal_box)

        r1 = QHBoxLayout()
        b1 = QPushButton("Calibrar Ritual (12×10)")
        b1.clicked.connect(lambda: self._start_calibrate_zone("Ritual Favours", 12, 10, "ritual"))
        r1.addWidget(b1)
        b2 = QPushButton("Calibrar Inventario (12×5)")
        b2.clicked.connect(lambda: self._start_calibrate_zone("Inventory", 12, 5, "inventory"))
        r1.addWidget(b2)
        clay.addLayout(r1)

        r2 = QHBoxLayout()
        b3 = QPushButton("Calibrar Stash (12×12)")
        b3.clicked.connect(lambda: self._start_calibrate_zone("Stash (12×12)", 12, 12, "stash"))
        r2.addWidget(b3)
        b4 = QPushButton("Calibrar Stash Quad (24×24)")
        b4.clicked.connect(lambda: self._start_calibrate_zone("Stash Quad (24×24)", 24, 24, "stash_quad"))
        r2.addWidget(b4)
        clay.addLayout(r2)

        b_reset = QPushButton("Restablecer zonas 16:9 a tu resolución actual")
        b_reset.clicked.connect(self._reset_default_zones)
        clay.addWidget(b_reset)
        lay.addWidget(cal_box)
        lay.addStretch(1)
        return w

    def _build_session_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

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
        act_show.triggered.connect(self.showNormal)
        act_scan = QAction("Escanear pantalla", self)
        act_scan.triggered.connect(self.trigger_grid_scan)
        act_refresh = QAction("Actualizar precios", self)
        act_refresh.triggered.connect(lambda: self.refresh_prices(force=True))
        act_quit = QAction("Salir", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addAction(act_scan)
        menu.addAction(act_refresh)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("PoE 2 Price Overlay v2")
        self.tray.show()

    def _setup_timers(self) -> None:
        # Silent background price refresh timer (default every 30 min)
        self._price_refresh_timer = QTimer(self)
        self._price_refresh_timer.timeout.connect(lambda: self.refresh_prices(force=True))
        interval_ms = max(10, self.config.auto_refresh_minutes) * 60 * 1000
        self._price_refresh_timer.start(interval_ms)

        # Lightweight Ritual reroll watcher (only runs when overlay badges are active!)
        self._ritual_watcher = QTimer(self)
        self._ritual_watcher.timeout.connect(self._poll_ritual_reroll)
        self._ritual_watcher.start(1100)

    def _connect_hotkey_signals(self) -> None:
        self._sig_scan_press.connect(self._handle_scan_press)
        self._sig_scan_release.connect(self._handle_scan_release)
        self._sig_hover_press.connect(self._handle_hover_press)
        self._sig_clear_press.connect(self.overlay.clear_all)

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
        )
        try:
            self.hotkeys.start()
        except Exception as exc:
            self.status_label.setText(f"Aviso: no se pudieron registrar atajos globales ({exc})")

    def _on_settings_changed(self) -> None:
        new_league = self.league_combo.currentText()
        new_source = self.source_combo.currentText()
        league_or_source_changed = (new_league != self.config.league) or (new_source != self.config.price_source)

        self.config.league = new_league
        self.config.price_source = new_source
        self.config.display_unit = str(self.unit_combo.currentData() or "auto")
        self.config.min_exalted_to_show = float(self.min_ex_spin.value())
        self.config.auto_detect_open_panels = self.auto_panel_cb.isChecked()
        self.config.auto_scan_ritual_reroll = self.ritual_reroll_cb.isChecked()
        self.config.read_stack_sizes = self.stacks_cb.isChecked()
        self.config.live_trade_for_rares = self.live_trade_cb.isChecked()
        self.config.divine_alert_sound = self.divine_alert_cb.isChecked()
        self.config.highlight_best_pick = self.divine_alert_cb.isChecked()
        self.config.only_when_poe2_focused = self.poe_only_checkbox.isChecked()
        self.config.save()

        self.overlay.update_settings(
            display_unit=self.config.display_unit,
            show_item_names=self.config.show_item_names,
            show_zone_totals=self.config.show_zone_totals,
            badge_opacity=self.config.badge_opacity,
        )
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
        self.config.hover_hotkey = self.hover_key_edit.text().strip().lower() or "f8"
        self.config.hold_to_show = self.hold_checkbox.isChecked()
        self.config.save()
        self.scan_now_btn.setText(f"Escanear ahora ({self.config.scan_hotkey.upper()})")
        self.hotkeys.update_keys(
            scan_key=self.config.scan_hotkey,
            hover_key=self.config.hover_hotkey,
            clear_key=self.config.clear_hotkey,
            hold_to_show=self.config.hold_to_show,
        )

    def refresh_prices(self, force: bool = False) -> None:
        if self._loader is not None and self._loader.isRunning():
            return
        self.refresh_btn.setEnabled(False)
        self.status_label.setText("Actualizando precios e íconos de PoE 2...")
        self._loader = _PriceLoaderThread(
            client=self.client,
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
        self._loader = None
        self.refresh_btn.setEnabled(True)

        self.league_combo.blockSignals(True)
        self.league_combo.clear()
        self.league_combo.addItems(leagues)
        idx = self.league_combo.findText(catalog.league)
        if idx >= 0:
            self.league_combo.setCurrentIndex(idx)
        self.league_combo.blockSignals(False)
        self.config.league = catalog.league
        self.config.save()

        msg = (
            f"Listo ({catalog.rates.source}) · {catalog.league} · "
            f"{len(catalog.entries)} ítems · 1 Div = {catalog.rates.exalted_per_divine:.0f} Ex\n"
            f"Atajos: {self.config.scan_hotkey.upper()} escanear cuadrícula · "
            f"{self.config.hover_hotkey.upper()} chequear ítem (Ctrl+C) · ESC ocultar"
        )
        self.status_label.setText(msg)
        self.overlay.show_toast(f"PoE 2 Overlay v2 listo · 1 Div = {catalog.rates.exalted_per_divine:.0f} Ex")

    def _on_prices_failed(self, err: str) -> None:
        self._loader = None
        self.refresh_btn.setEnabled(True)
        self.status_label.setText(f"Error cargando precios: {err}")

    def _poll_ritual_reroll(self) -> None:
        """Auto-rescan Ritual Favours when the player clicks Reroll while overlay is showing."""
        if not self.config.auto_scan_ritual_reroll or not self.overlay.has_scan_results:
            self._last_ritual_sig = None
            return
        if self.scanner is None or (self.config.only_when_poe2_focused and not is_poe2_foreground()):
            return
        ritual_zones = [z for z in self.config.zones if z.enabled and z.zone_type == "ritual"]
        if not ritual_zones:
            return

        try:
            screen_bgr, ox, oy = capture_screen_bgr()
        except Exception:
            return

        rz = ritual_zones[0]
        local = ScanZone(
            name=rz.name,
            x=rz.x - ox,
            y=rz.y - oy,
            width=rz.width,
            height=rz.height,
            cols=rz.cols,
            rows=rz.rows,
            enabled=True,
            zone_type=rz.zone_type,
        )
        if not is_panel_open(screen_bgr, local):
            self.overlay.clear_scan_results()
            self._last_ritual_sig = None
            return

        sig = compute_zone_signature(screen_bgr, local)
        if sig is None:
            return
        if self._last_ritual_sig is not None:
            diff = float(np.abs(sig - self._last_ritual_sig).mean())
            if diff > 9.5:
                self._last_ritual_sig = sig
                self.trigger_grid_scan(silent_empty=True)
        else:
            self._last_ritual_sig = sig

    def _handle_scan_press(self) -> None:
        if self.config.only_when_poe2_focused and not is_poe2_foreground():
            return
        if not self.config.hold_to_show and self.overlay.has_scan_results:
            self.overlay.clear_scan_results()
            self._last_ritual_sig = None
            return
        self.trigger_grid_scan()

    def _handle_scan_release(self) -> None:
        if self.config.hold_to_show:
            self.overlay.clear_scan_results()
            self._last_ritual_sig = None

    def trigger_grid_scan(self, silent_empty: bool = False) -> None:
        if self.scanner is None:
            self.overlay.show_toast("Cargando base de precios, espera un momento...")
            return

        was_visible = self.overlay.isVisible()
        if was_visible:
            self.overlay.hide()
            from PyQt6.QtWidgets import QApplication

            QApplication.processEvents()

        try:
            screen_bgr, ox, oy = capture_screen_bgr()
        except Exception as exc:
            self.status_label.setText(f"Error capturando pantalla: {exc}")
            return

        refined_zones: list[ScanZone] = []
        all_detections: list[DetectedItem] = []

        for zone in self.config.zones:
            if not zone.enabled:
                continue
            local_zone = ScanZone(
                name=zone.name,
                x=zone.x - ox,
                y=zone.y - oy,
                width=zone.width,
                height=zone.height,
                cols=zone.cols,
                rows=zone.rows,
                enabled=True,
                zone_type=zone.zone_type,
            )
            rz, dets = self.scanner.scan_zone(
                screen_bgr,
                local_zone,
                match_threshold=self.config.match_threshold,
                min_exalted=self.config.min_exalted_to_show,
                check_open=self.config.auto_detect_open_panels,
                read_stacks=self.config.read_stack_sizes,
                mark_best_pick=self.config.highlight_best_pick,
            )
            if zone.zone_type == "ritual" and dets:
                self._last_ritual_sig = compute_zone_signature(screen_bgr, rz)

            rz.x += ox
            rz.y += oy
            for d in dets:
                d.screen_x += ox
                d.screen_y += oy
            if dets:
                refined_zones.append(rz)
                all_detections.extend(dets)
                rec = self.tracker.record_scan(rz.name, dets)
                if rec is not None:
                    self._refresh_session_ui()

        if all_detections:
            self.overlay.set_scan_results(refined_zones, all_detections)
            self.status_label.setText(
                f"Escaneo completado: {len(all_detections)} ítems en {len(refined_zones)} zona(s)."
            )
            jackpots = find_divine_jackpots(all_detections, self.config.divine_alert_threshold)
            if jackpots:
                top = jackpots[0]
                lbl, _ = format_price(top.total_exalted, top.total_divine, display_unit="divine")
                key = f"{top.zone_name}:{top.entry.name}:{top.col},{top.row}"
                self.overlay.show_jackpot_banner(f"★ JACKPOT: {top.entry.name} ({lbl}) ★")
                if self.config.divine_alert_sound and key != self._last_alerted_jackpot:
                    self._last_alerted_jackpot = key
                    play_divine_chime()
        else:
            self.overlay.clear_scan_results()
            if not silent_empty:
                self.overlay.show_toast(
                    f"Sin ítems >= {self.config.min_exalted_to_show:.1f} ex en paneles abiertos "
                    f"(usa {self.config.hover_hotkey.upper()} para raros)"
                )

    def _handle_hover_press(self) -> None:
        if self.config.only_when_poe2_focused and not is_poe2_foreground():
            return
        if self.catalog is None:
            self.overlay.show_toast("Cargando catálogo de precios...")
            return

        cx, cy = get_cursor_pos()
        raw = trigger_copy_and_read_clipboard()
        if not raw:
            self.overlay.show_toast(
                "Pon el ratón sobre un ítem en PoE 2 y pulsa " + self.config.hover_hotkey.upper()
            )
            return

        res: Optional[ClipboardPriceResult] = price_clipboard_item(
            raw_text=raw,
            catalog=self.catalog,
            screen_x=cx,
            screen_y=cy,
            display_unit=self.config.display_unit,
            trade_client=self.trade_client,
            use_live_trade=self.config.live_trade_for_rares,
        )
        if res is None:
            self.overlay.show_toast("El portapapeles no contiene un ítem válido de PoE 2")
            return

        self._last_trade_url = res.trade_url
        self.overlay.set_hover_result(res)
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
        self.config.zones = OverlayConfig.default_zones_for_resolution(w, h)
        self.config.save()
        for z in self.config.zones:
            cb = self._zone_checkboxes.get(z.name)
            if cb is not None:
                cb.blockSignals(True)
                cb.setChecked(z.enabled)
                cb.setText(f"{z.name} ({z.cols}×{z.rows}) — ({z.x}, {z.y}) {z.width}×{z.height}")
                cb.blockSignals(False)
        self.overlay.show_toast(f"Zonas 16:9 restablecidas para {w}×{h}")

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

    def _quit_app(self) -> None:
        self._ritual_watcher.stop()
        self._price_refresh_timer.stop()
        self.hotkeys.stop()
        self.overlay.close()
        self.tray.hide()
        self.close()

    def closeEvent(self, event) -> None:
        self._ritual_watcher.stop()
        self._price_refresh_timer.stop()
        self.hotkeys.stop()
        self.overlay.close()
        self.tray.hide()
        super().closeEvent(event)
