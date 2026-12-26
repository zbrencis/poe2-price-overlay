"""Automated unit tests for PoE 2 Price Overlay v2."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from poe2_overlay.alerts import find_divine_jackpots
from poe2_overlay.clipboard_parser import parse_poe2_clipboard, price_clipboard_item
from poe2_overlay.config import OverlayConfig
from poe2_overlay.models import DetectedItem, EconomyRates, PriceEntry, format_price
from poe2_overlay.pricing import PriceCatalog, parse_grid_dims_from_icon_url
from poe2_overlay.session_tracker import SessionLootTracker
from poe2_overlay.stack_reader import StackSizeReader
from poe2_overlay.trade_api import PoE2TradeClient, _normalize_mod_pattern


def _sample_catalog(tmp_path: Path) -> PriceCatalog:
    rates = EconomyRates(league="Conquerors of Wraeclast", exalted_per_divine=345.0, chaos_per_divine=25.5)
    entries = [
        PriceEntry(
            item_id="exalted",
            name="Exalted Orb",
            category="Currency",
            exalted_value=1.0,
            divine_value=1.0 / 345.0,
            icon_url="https://assets.poe.ninja/poe2/items/exalted.webp",
        ),
        PriceEntry(
            item_id="divine",
            name="Divine Orb",
            category="Currency",
            exalted_value=345.0,
            divine_value=1.0,
            icon_url="https://assets.poe.ninja/poe2/items/divine.webp",
        ),
        PriceEntry(
            item_id="omen-light",
            name="Omen of Light",
            category="Ritual",
            exalted_value=4810.0,
            divine_value=4810.0 / 345.0,
            icon_url="https://assets.poe.ninja/poe2/items/omen_light.webp",
        ),
        PriceEntry(
            item_id="temporalis-clean",
            name="Temporalis",
            base_type="Silk Robe",
            category="UniqueArmours",
            exalted_value=805000.0,
            divine_value=2333.3,
            listing_count=36,
            corrupted=False,
            icon_url="https://web.poecdn.com/gen/image/WzI1LDE0LHsiZiI6IjJESXRlbXMvQXJtb3Vycy9Cb2R5QXJtb3Vycy9VbmlxdWVzL1BpbGdyaW1zSW1hZ2UiLCJ3IjoyLCJoIjozLCJzY2FsZSI6MSwicmVhbG0iOiJwb2UyIn1d/69db95b9aa/PilgrimsImage.png",
            grid_w=2,
            grid_h=3,
        ),
    ]
    return PriceCatalog(league="Conquerors of Wraeclast", rates=rates, entries=entries, icon_dir=tmp_path)


def test_parse_grid_dims_from_poecdn_url() -> None:
    url_2x3 = (
        "https://web.poecdn.com/gen/image/"
        "WzI1LDE0LHsiZiI6IjJESXRlbXMvQXJtb3Vycy9Cb2R5QXJtb3Vycy9VbmlxdWVzL1BpbGdyaW1zSW1hZ2UiLCJ3IjoyLCJoIjozLCJzY2FsZSI6MSwicmVhbG0iOiJwb2UyIn1d/"
        "69db95b9aa/PilgrimsImage.png"
    )
    assert parse_grid_dims_from_icon_url(url_2x3) == (2, 3)

    url_2x4 = (
        "https://web.poecdn.com/gen/image/"
        "WzI1LDE0LHsiZiI6IjJESXRlbXMvV2VhcG9ucy9Ud29IYW5kV2VhcG9ucy9Ud29IYW5kTWFjZXMvVW5pcXVlcy9TcGlkZXJWZXJpc2l1bU1hdWwiLCJ3IjoyLCJoIjo0LCJzY2FsZSI6MSwicmVhbG0iOiJwb2UyIn1d/"
        "3f1ea4708e/SpiderVerisiumMaul.png"
    )
    assert parse_grid_dims_from_icon_url(url_2x4) == (2, 4)


def test_format_price_tiers() -> None:
    lbl, tier = format_price(690.0, 2.0, "auto")
    assert lbl == "2.00d"
    assert tier == "divine"

    lbl2, tier2 = format_price(85.0, 0.25, "auto")
    assert lbl2 == "85 ex"
    assert tier2 == "high"

    lbl3, tier3 = format_price(15.0, 0.04, "auto")
    assert lbl3 == "15 ex"
    assert tier3 == "mid"

    lbl4, tier4 = format_price(2.5, 0.007, "auto")
    assert lbl4 == "2.5 ex"
    assert tier4 == "low"


def test_clipboard_currency_stack(tmp_path: Path) -> None:
    cat = _sample_catalog(tmp_path)
    raw = """Item Class: Stackable Currency
Rarity: Currency
Exalted Orb
--------
Stack Size: 20/20
--------
Augments a Rare item with a new random modifier
"""
    parsed = parse_poe2_clipboard(raw)
    assert parsed is not None
    assert parsed.name == "Exalted Orb"
    assert parsed.stack_size == 20

    res = price_clipboard_item(raw, cat, 500, 500)
    assert res is not None
    assert res.exalted_value == pytest.approx(20.0)
    assert res.price_label == "20 ex"
    assert any("20" in n for n in res.notes)


def test_clipboard_spanish_currency_and_tribute(tmp_path: Path) -> None:
    cat = _sample_catalog(tmp_path)
    raw = """Clase de objeto: Objetos monetarios apilables
Rareza: Objetos monetarios
Presagio de luz
--------
Tamaño de pila: 1/1
--------
Tributo: 4,810
"""
    parsed = parse_poe2_clipboard(raw)
    assert parsed is not None
    assert parsed.locale == "es"
    assert parsed.tribute_cost == 4810

    res = price_clipboard_item(raw, cat, 300, 300)
    assert res is not None
    assert res.tier == "divine"
    assert res.exalted_per_1k_tribute == pytest.approx(1000.0)
    assert any("Tributo" in n for n in res.notes)


def test_clipboard_spanish_rare_boots(tmp_path: Path) -> None:
    cat = _sample_catalog(tmp_path)
    raw = """Clase de objeto: Botas
Rareza: Raro
Paso de Tormenta
Zapatillas de Satén
--------
Escudo de energía: 140
--------
Nivel de objeto: 82
--------
35% de velocidad de movimiento aumentada
+110 a la vida máxima
+40% a la resistencia al fuego
+38% a la resistencia al frío
+35% a la resistencia al rayo
"""
    res = price_clipboard_item(raw, cat, 400, 400)
    assert res is not None
    assert res.tier in ("divine", "high")
    assert any("Move Speed" in n for n in res.notes)
    assert any("Ele Res" in n for n in res.notes)


def test_clipboard_unique_item(tmp_path: Path) -> None:
    cat = _sample_catalog(tmp_path)
    raw = """Item Class: Body Armours
Rarity: Unique
Temporalis
Silk Robe
--------
Energy Shield: 192 (augmented)
--------
Item Level: 82
--------
+135 to maximum Energy Shield
+17% to all Elemental Resistances
"""
    res = price_clipboard_item(raw, cat, 400, 400)
    assert res is not None
    assert res.tier == "divine"
    assert res.matched_entry is not None
    assert res.matched_entry.name == "Temporalis"


def test_trade_api_payload_and_normalization(tmp_path: Path) -> None:
    assert _normalize_mod_pattern("+112 to maximum Life (implicit)") == "# to maximum life"
    client = PoE2TradeClient(data_dir=tmp_path)
    client._stats_loaded = True
    client._stat_map = {"# to maximum life": "explicit.stat_3299347043"}
    parsed = parse_poe2_clipboard(
        "Item Class: Rings\nRarity: Rare\nTest Band\nGold Ring\n--------\n+100 to maximum Life\n"
    )
    assert parsed is not None
    payload = client.build_search_payload(parsed)
    assert payload["query"]["type"] == "Gold Ring"
    filters = payload["query"]["stats"][0]["filters"]
    assert filters[0]["id"] == "explicit.stat_3299347043"
    assert filters[0]["value"]["min"] == 80


def test_session_tracker_and_divine_alerts(tmp_path: Path) -> None:
    tracker = SessionLootTracker(data_dir=tmp_path)
    entry = PriceEntry(
        item_id="omen-light",
        name="Omen of Light",
        category="Ritual",
        exalted_value=4810.0,
        divine_value=13.94,
    )
    det = DetectedItem(
        zone_name="Ritual Favours",
        col=0,
        row=0,
        grid_w=1,
        grid_h=1,
        screen_x=100,
        screen_y=100,
        screen_w=55,
        screen_h=55,
        entry=entry,
        confidence=0.88,
    )
    assert len(find_divine_jackpots([det], 1.0)) == 1
    rec1 = tracker.record_scan("Ritual Favours", [det])
    assert rec1 is not None
    # Identical back-to-back scan is deduplicated
    assert tracker.record_scan("Ritual Favours", [det]) is None
    assert tracker.summary()["scans"] == 1
    csv_out = tracker.export_csv(tmp_path / "loot.csv")
    assert csv_out.exists()
    assert "Omen of Light" in csv_out.read_text(encoding="utf-8")


def test_stack_reader_synthetic_badge() -> None:
    reader = StackSizeReader()
    # Create synthetic dark-blue 56x56 cell with crisp white "20" in top-left
    im = Image.new("RGB", (56, 56), (12, 16, 36))
    draw = ImageDraw.Draw(im)
    font = None
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
    ):
        if Path(p).exists():
            font = ImageFont.truetype(p, 13)
            break
    draw.text((2, 1), "20", font=font, fill=(245, 245, 245))
    bgr = np.array(im)[:, :, ::-1].copy()
    assert reader.read_stack_size(bgr) == 20


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg = OverlayConfig.load(path=tmp_path / "missing.json", screen_w=2560, screen_h=1440)
    assert len(cfg.zones) == 4  # Ritual, Inventory, Stash 12x12, Stash Quad 24x24
    assert any(z.cols == 24 and z.rows == 24 for z in cfg.zones)
    cfg.min_exalted_to_show = 5.0
    saved = cfg.save(path=tmp_path / "config.json")
    loaded = OverlayConfig.load(path=saved)
    assert loaded.min_exalted_to_show == 5.0
    assert loaded.read_stack_sizes is True
    assert loaded.auto_detect_open_panels is True


def test_updater_semver_and_release_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    from poe2_overlay import updater

    assert updater.parse_semver("v2.1.0") == (2, 1, 0)
    assert updater.is_newer_version("v2.1.0", "2.0.1") is True
    assert updater.is_newer_version("v2.1.0", "2.1.0") is False
    assert updater.is_newer_version("2.0.1", "2.1.0") is False

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "tag_name": "v2.2.0",
                "html_url": "https://github.com/zbrencis/poe2-price-overlay/releases/tag/v2.2.0",
                "body": "Mejoras",
                "assets": [
                    {
                        "name": "PoE2PriceOverlay-Setup-v2.2.0.exe",
                        "browser_download_url": "https://example.com/Setup.exe",
                        "size": 70000000,
                    }
                ],
            }

    monkeypatch.setattr(updater.requests, "get", lambda *a, **kw: _FakeResp())
    info = updater.check_for_update(current_version="2.1.0")
    assert info.is_update_available is True
    assert info.latest_version == "2.2.0"
    assert info.installer_url == "https://example.com/Setup.exe"

