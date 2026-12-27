"""Persistent JSON configuration for PoE 2 Price Overlay v2."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import ScanZone


def default_data_dir() -> Path:
    """Return OS-appropriate application data directory."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "PoE2PriceOverlay"
    return Path.home() / ".config" / "poe2-price-overlay"


@dataclass
class OverlayConfig:
    league: str = "Conquerors of Wraeclast"
    price_source: str = "poe.ninja"  # "poe.ninja" (with poe2scout fallback) | "poe2scout"
    display_unit: str = "auto"  # "auto" | "exalted" | "divine"
    scan_hotkey: str = "f7"  # Hold or toggle to scan Ritual Favours
    filter_hotkey: str = "f6"  # Cycle Ritual quick-filter (All / >=5 Ex / >=20 Ex / >=1 Div)
    hover_hotkey: str = ""  # Empty = disabled (no conflict with PoE Overlay II / Exiled Exchange 2)
    clear_hotkey: str = "escape"
    hold_to_show: bool = False  # False = toggle on press; True = show while held
    min_exalted_to_show: float = 0.0  # -1.0 means ">= 1 Divine" dynamic preset
    match_threshold: float = 0.68
    show_item_names: bool = True
    show_zone_totals: bool = True
    badge_opacity: float = 0.96
    badge_scale: float = 1.22  # 1.0 = Normal, 1.22 = Grande (default), 1.45 = Extra Grande
    config_version: int = 4
    cache_ttl_minutes: int = 30
    auto_refresh_minutes: int = 30
    only_when_poe2_focused: bool = False
    auto_detect_open_panels: bool = True
    auto_scan_ritual_open: bool = True
    auto_scan_ritual_reroll: bool = True
    reroll_guard_enabled: bool = True
    defer_tracker_enabled: bool = True
    defer_min_exalted: float = 50.0
    read_stack_sizes: bool = True
    live_trade_for_rares: bool = False
    interactive_price_check: bool = False
    auto_price_on_ctrl_c: bool = False
    divine_alert_sound: bool = True
    divine_alert_volume: float = 0.16
    divine_alert_threshold: float = 1.0
    highlight_best_pick: bool = False
    screen_w: int = 0
    screen_h: int = 0
    zones: list[ScanZone] = field(default_factory=list)

    @classmethod
    def default_zones_for_resolution(cls, width: int = 1920, height: int = 1080) -> list[ScanZone]:
        """Compute height-scaled default zones for any resolution (1080p, 2K, 4K, 21:9, 16:10).

        PoE 2 scales UI panels proportionally to the 16:9 safe height rather than raw monitor width.
        Ritual Favours (12x10) and Expedition (12x11) are enabled by default; Inventory and Stash remain optional.
        """
        ui_h = min(float(height), float(width) * (9.0 / 16.0))
        ui_w = ui_h * (16.0 / 9.0)
        x_off = (float(width) - ui_w) * 0.5
        y_off = (float(height) - ui_h) * 0.5

        ritual = ScanZone(
            name="Ritual Favours",
            x=int(round(x_off + ui_w * 0.1590)),
            y=int(round(y_off + ui_h * 0.2456)),
            width=int(round(ui_w * 0.3290)),
            height=int(round(ui_h * 0.4893)),
            cols=12,
            rows=10,
            enabled=True,
            zone_type="ritual",
        )
        expedition = ScanZone(
            name="Expedition",
            x=int(round(x_off + ui_w * 0.1590)),
            y=int(round(y_off + ui_h * 0.2150)),
            width=int(round(ui_w * 0.3290)),
            height=int(round(ui_h * 0.5382)),
            cols=12,
            rows=11,
            enabled=True,
            zone_type="expedition",
        )
        inventory = ScanZone(
            name="Inventory",
            x=int(round(x_off + ui_w * 0.6620)),
            y=int(round(y_off + ui_h * 0.5463)),
            width=int(round(ui_w * 0.3290)),
            height=int(round(ui_h * 0.2438)),
            cols=12,
            rows=5,
            enabled=False,
            zone_type="inventory",
        )
        stash = ScanZone(
            name="Stash (12×12)",
            x=int(round(x_off + ui_w * 0.0095)),
            y=int(round(y_off + ui_h * 0.1450)),
            width=int(round(ui_w * 0.3290)),
            height=int(round(ui_h * 0.5850)),
            cols=12,
            rows=12,
            enabled=False,
            zone_type="stash",
        )
        stash_quad = ScanZone(
            name="Stash Quad (24×24)",
            x=int(round(x_off + ui_w * 0.0095)),
            y=int(round(y_off + ui_h * 0.1450)),
            width=int(round(ui_w * 0.3290)),
            height=int(round(ui_h * 0.5850)),
            cols=24,
            rows=24,
            enabled=False,
            zone_type="stash_quad",
        )
        return [ritual, expedition, inventory, stash, stash_quad]

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_version": self.config_version,
            "league": self.league,
            "price_source": self.price_source,
            "display_unit": self.display_unit,
            "scan_hotkey": self.scan_hotkey,
            "filter_hotkey": self.filter_hotkey,
            "hover_hotkey": self.hover_hotkey,
            "clear_hotkey": self.clear_hotkey,
            "hold_to_show": self.hold_to_show,
            "min_exalted_to_show": self.min_exalted_to_show,
            "match_threshold": self.match_threshold,
            "show_item_names": self.show_item_names,
            "show_zone_totals": self.show_zone_totals,
            "badge_opacity": self.badge_opacity,
            "badge_scale": self.badge_scale,
            "cache_ttl_minutes": self.cache_ttl_minutes,
            "auto_refresh_minutes": self.auto_refresh_minutes,
            "only_when_poe2_focused": self.only_when_poe2_focused,
            "auto_detect_open_panels": self.auto_detect_open_panels,
            "auto_scan_ritual_open": self.auto_scan_ritual_open,
            "auto_scan_ritual_reroll": self.auto_scan_ritual_reroll,
            "reroll_guard_enabled": self.reroll_guard_enabled,
            "defer_tracker_enabled": self.defer_tracker_enabled,
            "defer_min_exalted": self.defer_min_exalted,
            "read_stack_sizes": self.read_stack_sizes,
            "live_trade_for_rares": self.live_trade_for_rares,
            "interactive_price_check": self.interactive_price_check,
            "auto_price_on_ctrl_c": self.auto_price_on_ctrl_c,
            "divine_alert_sound": self.divine_alert_sound,
            "divine_alert_volume": self.divine_alert_volume,
            "divine_alert_threshold": self.divine_alert_threshold,
            "highlight_best_pick": self.highlight_best_pick,
            "screen_w": self.screen_w,
            "screen_h": self.screen_h,
            "zones": [z.to_dict() for z in self.zones],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OverlayConfig":
        zones = [ScanZone.from_dict(z) for z in data.get("zones", [])]
        cfg_ver = int(data.get("config_version", 1))
        min_ex = float(data.get("min_exalted_to_show", cls.min_exalted_to_show))
        opacity = float(data.get("badge_opacity", cls.badge_opacity))
        hover_hk = str(data.get("hover_hotkey", cls.hover_hotkey))
        auto_ctrl_c = bool(data.get("auto_price_on_ctrl_c", cls.auto_price_on_ctrl_c))
        highlight_top = bool(data.get("highlight_best_pick", cls.highlight_best_pick))
        auto_open = bool(data.get("auto_scan_ritual_open", cls.auto_scan_ritual_open))
        # One-time migrations from earlier defaults
        if cfg_ver < 2:
            if abs(min_ex - 1.0) < 1e-6:
                min_ex = 0.0
            if abs(opacity - 0.92) < 1e-6:
                opacity = 0.96
        if cfg_ver < 4:
            # v2.6.0 Ritual/Expedition focus: disable Inventory & clipboard/unit-item hooks to avoid conflicts
            for z in zones:
                if z.zone_type not in ("ritual", "expedition"):
                    z.enabled = False
            if hover_hk.strip().lower() in ("f8", "ctrl+c"):
                hover_hk = ""
            auto_ctrl_c = False
            highlight_top = False
            auto_open = True
        return cls(
            config_version=4,
            league=str(data.get("league", cls.league)),
            price_source=str(data.get("price_source", cls.price_source)),
            display_unit=str(data.get("display_unit", cls.display_unit)),
            scan_hotkey=str(data.get("scan_hotkey", cls.scan_hotkey)),
            filter_hotkey=str(data.get("filter_hotkey", cls.filter_hotkey)),
            hover_hotkey=hover_hk,
            clear_hotkey=str(data.get("clear_hotkey", cls.clear_hotkey)),
            hold_to_show=bool(data.get("hold_to_show", cls.hold_to_show)),
            min_exalted_to_show=min_ex,
            match_threshold=float(data.get("match_threshold", cls.match_threshold)),
            show_item_names=bool(data.get("show_item_names", cls.show_item_names)),
            show_zone_totals=bool(data.get("show_zone_totals", cls.show_zone_totals)),
            badge_opacity=opacity,
            badge_scale=float(data.get("badge_scale", cls.badge_scale)),
            cache_ttl_minutes=int(data.get("cache_ttl_minutes", cls.cache_ttl_minutes)),
            auto_refresh_minutes=int(data.get("auto_refresh_minutes", cls.auto_refresh_minutes)),
            only_when_poe2_focused=bool(data.get("only_when_poe2_focused", cls.only_when_poe2_focused)),
            auto_detect_open_panels=bool(data.get("auto_detect_open_panels", cls.auto_detect_open_panels)),
            auto_scan_ritual_open=auto_open,
            auto_scan_ritual_reroll=bool(data.get("auto_scan_ritual_reroll", cls.auto_scan_ritual_reroll)),
            reroll_guard_enabled=bool(data.get("reroll_guard_enabled", cls.reroll_guard_enabled)),
            defer_tracker_enabled=bool(data.get("defer_tracker_enabled", cls.defer_tracker_enabled)),
            defer_min_exalted=float(data.get("defer_min_exalted", cls.defer_min_exalted)),
            read_stack_sizes=bool(data.get("read_stack_sizes", cls.read_stack_sizes)),
            live_trade_for_rares=bool(data.get("live_trade_for_rares", cls.live_trade_for_rares)),
            interactive_price_check=bool(data.get("interactive_price_check", cls.interactive_price_check)),
            auto_price_on_ctrl_c=auto_ctrl_c,
            divine_alert_sound=bool(data.get("divine_alert_sound", cls.divine_alert_sound)),
            divine_alert_volume=max(0.04, min(0.45, float(data.get("divine_alert_volume", cls.divine_alert_volume)))),
            divine_alert_threshold=float(data.get("divine_alert_threshold", cls.divine_alert_threshold)),
            highlight_best_pick=highlight_top,
            screen_w=int(data.get("screen_w", 0) or 0),
            screen_h=int(data.get("screen_h", 0) or 0),
            zones=zones,
        )

    @classmethod
    def load(cls, path: Path | None = None, screen_w: int = 1920, screen_h: int = 1080) -> "OverlayConfig":
        cfg_path = path or (default_data_dir() / "config.json")
        if cfg_path.exists():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                cfg = cls.from_dict(data)
                defaults = cls.default_zones_for_resolution(screen_w, screen_h)
                if not cfg.zones:
                    cfg.zones = defaults
                elif cfg.screen_w != screen_w or cfg.screen_h != screen_h:
                    # Screen resolution or DPI changed (e.g. 1080p -> 2K/4K): auto-rescale default zones
                    enabled_by_type = {z.zone_type: z.enabled for z in cfg.zones}
                    for dz in defaults:
                        if dz.zone_type in enabled_by_type:
                            dz.enabled = enabled_by_type[dz.zone_type]
                    cfg.zones = defaults
                else:
                    # Ensure Expedition zone exists for users upgrading from earlier versions
                    existing_types = {z.zone_type for z in cfg.zones}
                    for dz in defaults:
                        if dz.zone_type == "expedition" and "expedition" not in existing_types:
                            cfg.zones.insert(1, dz)
                cfg.screen_w = screen_w
                cfg.screen_h = screen_h
                return cfg
            except Exception:
                pass
        return cls(
            screen_w=screen_w,
            screen_h=screen_h,
            zones=cls.default_zones_for_resolution(screen_w, screen_h),
        )

    def save(self, path: Path | None = None) -> Path:
        cfg_path = path or (default_data_dir() / "config.json")
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return cfg_path
