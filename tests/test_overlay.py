"""Automated unit tests for PoE 2 Price Overlay v2."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from poe2_overlay.alerts import find_divine_jackpots
from poe2_overlay.clipboard_parser import parse_poe2_clipboard, price_clipboard_item
from poe2_overlay.config import OverlayConfig
from poe2_overlay.models import DetectedItem, EconomyRates, PriceEntry, format_price, format_price_parts
from poe2_overlay.pricing import PriceCatalog, parse_grid_dims_from_icon_url
from poe2_overlay.session_tracker import SessionLootTracker
from poe2_overlay.stack_reader import StackSizeReader
from poe2_overlay.trade_api import PoE2TradeClient, _normalize_mod_pattern, extract_item_equipment_values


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


def test_format_price_parts_currency_icons() -> None:
    assert format_price_parts(350.0, 1.0, "auto", divine_per_mirror=2000.0) == ("1", "divine", "divine")
    assert format_price_parts(10500.0, 30.0, "auto", divine_per_mirror=2000.0) == ("30", "divine", "divine")
    assert format_price_parts(25.0, 0.07, "auto", divine_per_mirror=2000.0) == ("25", "exalted", "mid")
    assert format_price_parts(700000.0, 2000.0, "auto", divine_per_mirror=2000.0) == ("1", "mirror", "mirror")


def test_format_price_parts_round_whole() -> None:
    assert format_price_parts(0.3, 0.001, "auto", round_whole=True) == ("<1", "exalted", "low")
    assert format_price_parts(0.8, 0.002, "auto", round_whole=True) == ("1", "exalted", "low")
    assert format_price_parts(7.4, 0.02, "auto", round_whole=True) == ("7", "exalted", "low")
    assert format_price_parts(49.6, 0.14, "auto", round_whole=True) == ("50", "exalted", "mid")
    assert format_price_parts(1903.0, 5.4, "auto", round_whole=True) == ("5", "divine", "divine")
    assert format_price_parts(560.0, 1.6, "auto", round_whole=True) == ("2", "divine", "divine")
    assert format_price_parts(700000.0, 2000.0, "auto", divine_per_mirror=2000.0, round_whole=True) == (
        "1",
        "mirror",
        "mirror",
    )


def test_hotkey_spec_and_ritual_only_migration() -> None:
    from poe2_overlay.hotkeys import is_native_ctrl_c, parse_hotkey_spec

    assert parse_hotkey_spec("ctrl+c") == (frozenset({"ctrl"}), "c")
    assert parse_hotkey_spec("Control + D") == (frozenset({"ctrl"}), "d")
    assert parse_hotkey_spec("alt+d") == (frozenset({"alt"}), "d")
    assert parse_hotkey_spec("F8") == (frozenset(), "f8")
    assert is_native_ctrl_c("ctrl+c") is True
    assert is_native_ctrl_c("Control+C") is True
    assert is_native_ctrl_c("alt+d") is False
    assert is_native_ctrl_c("f8") is False

    migrated = OverlayConfig.from_dict(
        {
            "config_version": 3,
            "hover_hotkey": "ctrl+c",
            "auto_price_on_ctrl_c": True,
            "zones": [
                {"name": "Ritual Favours", "x": 10, "y": 10, "width": 500, "height": 500, "cols": 12, "rows": 10, "enabled": True, "zone_type": "ritual"},
                {"name": "Inventory", "x": 1000, "y": 500, "width": 500, "height": 250, "cols": 12, "rows": 5, "enabled": True, "zone_type": "inventory"},
            ],
        }
    )
    assert migrated.config_version == 4
    assert migrated.hover_hotkey == ""
    assert migrated.auto_price_on_ctrl_c is False
    assert migrated.auto_scan_ritual_open is True
    assert migrated.zones[0].enabled is True
    assert migrated.zones[1].enabled is False

    preserved = OverlayConfig.from_dict({"config_version": 3, "hover_hotkey": "alt+d"})
    assert preserved.hover_hotkey == "alt+d"
    assert preserved.config_version == 4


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
    assert _normalize_mod_pattern("Grants Skill: Level 19 Frostflame (Max Level 20)") == "grants skill: level # frostflame"
    client = PoE2TradeClient(data_dir=tmp_path)
    client._stats_loaded = True
    client._stat_map = {"# to maximum life": "explicit.stat_3299347043"}
    client._stat_by_group = {("explicit", "# to maximum life"): "explicit.stat_3299347043"}
    parsed = parse_poe2_clipboard(
        "Item Class: Rings\nRarity: Rare\nTest Band\nGold Ring\n--------\n+100 to maximum Life\n"
    )
    assert parsed is not None
    payload = client.build_search_payload(parsed)
    assert payload["query"]["filters"]["type_filters"]["filters"]["category"]["option"] == "accessory.ring"
    assert payload["query"]["filters"]["trade_filters"]["filters"]["collapse"]["option"] == "true"
    assert payload["query"]["status"]["option"] == "securable"
    filters = payload["query"]["stats"][0]["filters"]
    assert filters[0]["id"] == "explicit.stat_3299347043"
    assert filters[0]["value"]["min"] == 80


def test_blueflame_bracers_granted_skill_live_trade2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cat = _sample_catalog(tmp_path)
    # Add generic poe.ninja 1 ex floor price for Blueflame Bracers
    cat.entries.append(
        PriceEntry(
            item_id="blueflame-bracers",
            name="Blueflame Bracers",
            base_type="Goldcast Cuffs",
            category="UniqueArmours",
            exalted_value=1.0,
            divine_value=1.0 / 345.0,
            listing_count=400,
        )
    )
    cat._rebuild_indices()

    raw = """Item Class: Gloves
Rarity: Unique
Blueflame Bracers
Goldcast Cuffs
--------
Quality: +20% (augmented)
Armour: 131 (augmented)
Energy Shield: 40 (augmented)
--------
Requirements:
Level: 33
Str: 24
Int: 24
--------
Sockets: S S S
--------
Item Level: 82
--------
+13% to Chaos Resistance (implicit)
--------
Grants Skill: Level 19 Frostflame (Max Level 20)
--------
122% increased Armour and Energy Shield
100% of Fire Damage Converted to Cold Damage
+30% to Fire Resistance
+21% to Cold Resistance
Cold Damage from Hits also Contributes to Flammability and Ignite Magnitudes
--------
Corrupted
--------
The secret was lost with its maker.
"""
    parsed = parse_poe2_clipboard(raw)
    assert parsed is not None
    assert parsed.rarity == "Unique"
    assert parsed.name == "Blueflame Bracers"
    assert parsed.base_type == "Goldcast Cuffs"
    assert parsed.sockets == 3
    assert parsed.corrupted is True
    assert parsed.properties.get("Energy Shield") == "40"
    assert parsed.granted_skills == [("Frostflame", 20)]
    assert parsed.implicit_mods == ["+13% to Chaos Resistance (implicit)"]

    client = PoE2TradeClient(data_dir=tmp_path)
    client._stats_loaded = True
    client._leagues_loaded = True
    client._ingest_stats_payload(
        {
            "result": [
                {
                    "id": "skill",
                    "entries": [
                        {"id": "skill.frostflame_reservation", "text": "Grants Skill: Level # Frostflame"}
                    ],
                },
                {
                    "id": "implicit",
                    "entries": [
                        {"id": "implicit.stat_2923486259", "text": "#% to Chaos Resistance"}
                    ],
                },
            ]
        }
    )

    cands = client.build_search_candidates(parsed)
    assert len(cands) >= 3
    tier1_q = cands[0][0]["query"]
    assert tier1_q["name"] == "Blueflame Bracers"
    assert tier1_q["filters"]["equipment_filters"]["filters"]["rune_sockets"]["min"] == 3
    assert tier1_q["filters"]["misc_filters"]["filters"]["corrupted"]["option"] == "true"
    t1_ids = {f["id"]: f for f in tier1_q["stats"][0]["filters"]}
    assert t1_ids["skill.frostflame_reservation"]["value"]["min"] == 20
    assert "implicit.stat_2923486259" in t1_ids

    # Simulate Tier 1 returning 0 exact matches (very rare implicit+3-socket combo) and Tier 2 returning 22 matches at 30d+
    call_count = {"post": 0}

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload
            self.headers: dict[str, str] = {}

        def json(self) -> dict:
            return self._payload

    def _fake_post(url: str, json: dict, timeout: float = 5.0):
        call_count["post"] += 1
        if call_count["post"] == 1:
            return _FakeResp(200, {"id": "q_empty", "result": [], "total": 0})
        return _FakeResp(200, {"id": "q_lv20", "result": ["id1", "id2", "id3", "id4"], "total": 22})

    def _fake_get(url: str, params=None, timeout: float = 5.0):
        return _FakeResp(
            200,
            {
                "result": [
                    {"listing": {"account": {"name": "a1"}, "price": {"amount": 28, "currency": "divine"}}},
                    {"listing": {"account": {"name": "a2"}, "price": {"amount": 30, "currency": "divine"}}},
                    {"listing": {"account": {"name": "a3"}, "price": {"amount": 30, "currency": "divine"}}},
                    {"listing": {"account": {"name": "a4"}, "price": {"amount": 35, "currency": "divine"}}},
                ]
            },
        )

    monkeypatch.setattr(client.session, "post", _fake_post)
    monkeypatch.setattr(client.session, "get", _fake_get)

    res = price_clipboard_item(raw, cat, 500, 500, trade_client=client, use_live_trade=True)
    assert res is not None
    assert res.tier == "divine"
    assert res.source == "PoE 2 Trade Oficial"
    assert "30.0d" in res.price_label
    assert any("Lv20+ Frostflame" in tag for tag in res.filter_tags)
    assert res.base_floor_label == "1.0 ex"
    assert "q_lv20" in res.trade_url

    # Also verify honest fallback labeling when live Trade2 is offline / disabled
    res_offline = price_clipboard_item(raw, cat, 500, 500, trade_client=client, use_live_trade=False)
    assert res_offline is not None
    assert "(base)" in res_offline.price_label
    assert "?q=" in res_offline.trade_url
    assert any("base" in n.lower() for n in res_offline.notes)


def test_foe_tread_boots_interactive_desecrated_cdr_trade2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cat = _sample_catalog(tmp_path)
    raw = """Item Class: Boots
Rarity: Rare
Foe Tread
Sekhema Sandals
--------
Quality: +20% (augmented)
Energy Shield: 169 (augmented)
--------
Requirements:
Level: 80
Int: 108
--------
Item Level: 84
--------
Can roll Chronomancy modifiers (implicit)
--------
+22 to Intelligence (rune)
16% increased Energy Shield Recharge Rate (rune)
--------
35% increased Movement Speed
+58 to maximum Energy Shield
+108 to maximum Mana
26% increased Cooldown Recovery Rate (desecrated)
"""
    parsed = parse_poe2_clipboard(raw)
    assert parsed is not None
    assert parsed.rarity == "Rare"
    assert parsed.name == "Foe Tread"
    assert parsed.base_type == "Sekhema Sandals"
    assert parsed.properties.get("Energy Shield") == "169"
    assert parsed.desecrated_mods == ["26% increased Cooldown Recovery Rate (desecrated)"]

    client = PoE2TradeClient(data_dir=tmp_path)
    client._stats_loaded = True
    client._leagues_loaded = True
    client._ingest_stats_payload(
        {
            "result": [
                {
                    "id": "explicit",
                    "entries": [
                        {"id": "explicit.stat_2250533757", "text": "#% increased Movement Speed"},
                        {"id": "explicit.stat_2375316951", "text": "#% increased Cooldown Recovery Rate"},
                        {"id": "explicit.stat_3489782002", "text": "# to maximum Energy Shield"},
                        {"id": "explicit.stat_1050105434", "text": "# to maximum Mana"},
                        {"id": "explicit.stat_328541901", "text": "# to Intelligence"},
                    ],
                },
                {
                    "id": "desecrated",
                    "entries": [
                        {"id": "desecrated.stat_2375316951", "text": "#% increased Cooldown Recovery Rate"},
                    ],
                },
                {
                    "id": "fractured",
                    "entries": [
                        {"id": "fractured.stat_2375316951", "text": "#% increased Cooldown Recovery Rate"},
                    ],
                },
                {
                    "id": "rune",
                    "entries": [
                        {"id": "rune.stat_3132681620", "text": "Can roll Chronomancy modifiers"},
                    ],
                },
            ]
        }
    )

    opts = client.extract_interactive_stats(parsed)
    checked_mods = [o.mod_text for o in opts if o.checked]
    # Top 2 defaults MUST include Movement Speed + Cooldown Recovery Rate (not generic ES/Mana!)
    assert any("Movement Speed" in m for m in checked_mods)
    assert any("Cooldown Recovery Rate" in m for m in checked_mods)
    assert len(checked_mods) == 2

    cdr_opt = next(o for o in opts if "Cooldown Recovery Rate" in o.mod_text)
    assert cdr_opt.mod_kind == "desecrated"
    assert set(cdr_opt.trade_ids) == {
        "explicit.stat_2375316951",
        "desecrated.stat_2375316951",
        "fractured.stat_2375316951",
    }

    # Build payload with default top 2 checked and verify COUNT>=1 multi-ID group for CDR
    payload, _labels = client.build_custom_payload(parsed, opts)
    q = payload["query"]
    assert q["filters"]["type_filters"]["filters"]["category"]["option"] == "armour.boots"
    count_groups = [g for g in q["stats"] if g.get("type") == "count"]
    assert len(count_groups) == 1
    assert count_groups[0]["value"] == {"min": 1}
    assert {f["id"] for f in count_groups[0]["filters"]} == {
        "explicit.stat_2375316951",
        "desecrated.stat_2375316951",
        "fractured.stat_2375316951",
    }

    # Verify live custom search returns rich TradeListingEntry rows (18d, 25d)
    class _FakeResp:
        def __init__(self, status_code: int, body: dict) -> None:
            self.status_code = status_code
            self._body = body
            self.headers: dict[str, str] = {}

        def json(self) -> dict:
            return self._body

    monkeypatch.setattr(
        client.session,
        "post",
        lambda *a, **kw: _FakeResp(200, {"id": "q_boots", "result": ["r1", "r2"], "total": 50}),
    )
    monkeypatch.setattr(
        client.session,
        "get",
        lambda *a, **kw: _FakeResp(
            200,
            {
                "result": [
                    {
                        "listing": {
                            "indexed": "2026-12-25T10:00:00Z",
                            "account": {"name": "xDfishk0#6368"},
                            "price": {"amount": 18, "currency": "divine"},
                        },
                        "item": {
                            "ilvl": 84,
                            "properties": [{"name": "Energy Shield", "values": [["255", 1]]}],
                        },
                    },
                    {
                        "listing": {
                            "indexed": "2026-12-25T09:00:00Z",
                            "account": {"name": "Newerhod#2053"},
                            "price": {"amount": 25, "currency": "divine"},
                        },
                        "item": {
                            "ilvl": 82,
                            "properties": [{"name": "Energy Shield", "values": [["199", 1]]}],
                        },
                    },
                ]
            },
        ),
    )

    quote = client.search_custom_filters(parsed, opts, cat.league, cat.rates)
    assert quote.total_matches == 50
    assert len(quote.listings) == 2
    assert quote.listings[0].price_label == "18d"
    assert quote.listings[0].account_name == "xDfishk0#6368"
    assert "255 ES" in quote.listings[0].item_summary
    assert quote.median_exalted == pytest.approx(21.5 * cat.rates.exalted_per_divine)


def test_all_equipment_attributes_and_local_stat_matching(tmp_path: Path) -> None:
    assert _normalize_mod_pattern("#% increased Armour and Energy Shield (Local)") == "#% increased armour and energy shield"
    raw_bow = """Item Class: Bows
Rarity: Rare
Doom Song
Dualstring Bow
--------
Quality: +20% (augmented)
Physical Damage: 120-260 (augmented)
Elemental Damage: 40-80 (augmented)
Critical Hit Chance: 8.50% (augmented)
Attacks per Second: 1.50 (augmented)
--------
Sockets: S S S
--------
Item Level: 83
--------
120% increased Physical Damage
"""
    parsed = parse_poe2_clipboard(raw_bow)
    assert parsed is not None
    eq = extract_item_equipment_values(parsed)
    assert eq["ilvl"] == 83.0
    assert eq["quality"] == 20.0
    assert eq["rune_sockets"] == 3.0
    assert eq["crit"] == pytest.approx(8.5)
    assert eq["aps"] == pytest.approx(1.5)
    assert eq["pdps"] == pytest.approx(285.0)
    assert eq["edps"] == pytest.approx(90.0)
    assert eq["dps"] == pytest.approx(375.0)

    client = PoE2TradeClient(data_dir=tmp_path)
    client._stats_loaded = True
    client._ingest_stats_payload(
        {
            "result": [
                {
                    "id": "explicit",
                    "entries": [
                        {"id": "explicit.stat_1509134228", "text": "#% increased Physical Damage (Local)"}
                    ],
                }
            ]
        }
    )
    opts = client.extract_interactive_stats(parsed)
    assert opts[0].trade_ids == ["explicit.stat_1509134228"]

    payload, _labels = client.build_custom_payload(
        parsed,
        opts,
        equip_filters={"ilvl": 83, "quality": 20, "dps": 320, "crit": 8.0, "aps": 1.4, "rune_sockets": 3},
        corrupted_filter="false",
    )
    f = payload["query"]["filters"]
    assert f["type_filters"]["filters"]["ilvl"]["min"] == 83
    assert f["type_filters"]["filters"]["quality"]["min"] == 20
    assert f["equipment_filters"]["filters"]["dps"]["min"] == 320
    assert f["equipment_filters"]["filters"]["crit"]["min"] == pytest.approx(8.0)
    assert f["equipment_filters"]["filters"]["aps"]["min"] == pytest.approx(1.4)
    assert f["equipment_filters"]["filters"]["rune_sockets"]["min"] == 3
    assert f["misc_filters"]["filters"]["corrupted"]["option"] == "false"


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
    assert len(cfg.zones) == 5  # Ritual, Expedition, Inventory, Stash 12x12, Stash Quad 24x24
    assert any(z.cols == 24 and z.rows == 24 for z in cfg.zones)
    assert cfg.highlight_best_pick is False
    assert cfg.filter_hotkey == "f6"
    assert cfg.reroll_guard_enabled is True
    assert cfg.defer_tracker_enabled is True
    cfg.min_exalted_to_show = 5.0
    saved = cfg.save(path=tmp_path / "config.json")
    loaded = OverlayConfig.load(path=saved)
    assert loaded.min_exalted_to_show == 5.0
    assert loaded.filter_hotkey == "f6"
    assert loaded.reroll_guard_enabled is True
    assert loaded.defer_tracker_enabled is True
    assert loaded.read_stack_sizes is True
    assert loaded.auto_detect_open_panels is True


def test_defer_tracker_workflow(tmp_path: Path) -> None:
    from poe2_overlay.defer_tracker import DeferTracker

    tracker = DeferTracker(data_dir=tmp_path)
    omen = DetectedItem(
        zone_name="Ritual Favours",
        col=0,
        row=2,
        grid_w=1,
        grid_h=1,
        screen_x=100,
        screen_y=200,
        screen_w=55,
        screen_h=55,
        entry=PriceEntry(
            item_id="sinistral-erasure",
            name="Omen of Sinistral Erasure",
            category="Ritual",
            exalted_value=1900.0,
            divine_value=5.4,
        ),
        confidence=0.71,
        dimmed=True,
    )
    cheap = DetectedItem(
        zone_name="Ritual Favours",
        col=1,
        row=0,
        grid_w=2,
        grid_h=2,
        screen_x=160,
        screen_y=100,
        screen_w=110,
        screen_h=110,
        entry=PriceEntry(
            item_id="crown-thorns",
            name="Crown of Thorns",
            category="UniqueArmours",
            exalted_value=0.3,
            divine_value=0.001,
        ),
        confidence=0.78,
    )

    # Altar 1: spots 5.4 Div Omen -> tracked, not returned yet, not pending-other since it's here
    pending1, returned1 = tracker.observe_ritual_scan([omen, cheap])
    assert pending1 == []
    assert returned1 == []
    assert len(tracker.pending_items()) == 1
    assert tracker.pending_items()[0].times_seen == 1

    # Re-scanning identical Altar 1 does NOT bump times_seen
    tracker.observe_ritual_scan([omen, cheap])
    assert tracker.pending_items()[0].times_seen == 1

    # Altar 2 (reroll without the Omen): Omen shows in pending_other so player knows it's deferred!
    pending2, returned2 = tracker.observe_ritual_scan([cheap])
    assert [p.name for p in pending2] == ["Omen of Sinistral Erasure"]
    assert returned2 == []

    # Altar 3 (Omen reappears in a new altar layout!): detected in returned!
    omen_moved = DetectedItem(
        zone_name="Ritual Favours",
        col=3,
        row=1,
        grid_w=1,
        grid_h=1,
        screen_x=280,
        screen_y=155,
        screen_w=55,
        screen_h=55,
        entry=omen.entry,
        confidence=0.74,
    )
    pending3, returned3 = tracker.observe_ritual_scan([omen_moved])
    assert pending3 == []
    assert [r.name for r in returned3] == ["Omen of Sinistral Erasure"]
    assert returned3[0].times_seen == 2

    # Persists across reload & mark_bought clears it from pending
    reloaded = DeferTracker(data_dir=tmp_path)
    assert len(reloaded.pending_items()) == 1
    assert reloaded.mark_bought("Omen of Sinistral Erasure") is True
    assert reloaded.pending_items() == []


def test_scanner_edge_and_border_leak_guards() -> None:
    from poe2_overlay.scanner import _compute_border_leak, _compute_grad_mag, _compute_grad_zncc

    # Synthetic textured 32x32 icon (sharp cross/ring detail) vs smooth bright center blob
    tpl = np.zeros((32, 32, 3), dtype=np.uint8)
    alpha = np.zeros((32, 32), dtype=np.uint8)
    yy, xx = np.ogrid[:32, :32]
    r2 = (xx - 16) ** 2 + (yy - 16) ** 2
    alpha[r2 <= 100] = 255
    tpl[r2 <= 100] = (90, 110, 140)
    # Add crisp internal texture lines
    tpl[12:20, 14:16] = (230, 230, 230)
    tpl[14:16, 12:20] = (20, 20, 20)
    tpl[18:22, 18:22] = (240, 200, 160)
    mask = (alpha > 110).astype(np.uint8) * 255
    tgrad = _compute_grad_mag(tpl)

    assert _compute_grad_zncc(tpl, tgrad, mask) > 0.99

    # Smooth bright-center blob (like a shiny belt buckle or ring gem) has poor edge correlation
    blob = np.zeros((32, 32, 3), dtype=np.uint8)
    dist = np.sqrt(r2)
    val = np.clip(220 - dist * 16, 15, 220).astype(np.uint8)
    blob[:, :, 0] = val
    blob[:, :, 1] = val
    blob[:, :, 2] = val
    assert _compute_grad_zncc(blob, tgrad, mask) < 0.34

    # Dark slot background around transparent margin -> low leak; bright belt strap across margin -> high leak
    dark_slot = np.full((32, 32, 3), 18, dtype=np.uint8)
    assert _compute_border_leak(dark_slot, alpha, is_stackable=False) < 0.05

    belt_spill = np.full((32, 32, 3), 95, dtype=np.uint8)
    assert _compute_border_leak(belt_spill, alpha, is_stackable=False) > 0.90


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


def _draw_synthetic_poe2_grid(
    W: int,
    H: int,
    gx: int,
    gy: int,
    cols: int,
    rows: int,
    cell: float,
) -> np.ndarray:
    """Render a realistic dark obsidian PoE 2 grid over a noisy gameplay background."""
    rng = np.random.default_rng(42)
    img = rng.integers(55, 130, size=(H, W, 3), dtype=np.uint8)
    gw = int(round(cols * cell))
    gh = int(round(rows * cell))
    # Dark obsidian slot interior
    img[gy : gy + gh, gx : gx + gw] = (18, 16, 15)
    # Crisp PoE 2 bronze/grey cell borders (thickness scales with resolution)
    thick = max(1, int(round(H / 1080.0)))
    border_col = (72, 76, 84)
    for c in range(cols + 1):
        x = min(W - 1, gx + int(round(c * cell)))
        img[gy : gy + gh, max(0, x - thick // 2) : min(W, x + (thick + 1) // 2)] = border_col
    for r in range(rows + 1):
        y = min(H - 1, gy + int(round(r * cell)))
        img[max(0, y - thick // 2) : min(H, y + (thick + 1) // 2), gx : gx + gw] = border_col
    # Add some bright item silhouettes inside a few cells
    for r, c in [(1, 2), (2, 5), (4, 8), (6, 3)]:
        if r < rows and c < cols:
            cx0 = gx + int(round((c + 0.22) * cell))
            cy0 = gy + int(round((r + 0.22) * cell))
            cx1 = gx + int(round((c + 0.78) * cell))
            cy1 = gy + int(round((r + 0.78) * cell))
            img[cy0:cy1, cx0:cx1] = (170, 195, 220)
    return img


@pytest.mark.parametrize(
    "W,H,shift_x,shift_y,zone_type",
    [
        (1920, 1080, 0, 0, "ritual"),
        (2560, 1440, 95, -45, "ritual"),
        (3840, 2160, -140, 80, "ritual"),
        (3440, 1440, -180, 30, "ritual"),
        (2560, 1440, 80, 40, "expedition"),
    ],
)
def test_locate_grid_zone_multi_resolution_and_expedition(
    W: int, H: int, shift_x: int, shift_y: int, zone_type: str
) -> None:
    from poe2_overlay.grid_detector import is_panel_open, locate_grid_zone

    zones = OverlayConfig.default_zones_for_resolution(W, H)
    zone = next(z for z in zones if z.zone_type == zone_type)

    true_x = max(40, zone.x + shift_x)
    true_y = max(40, zone.y + shift_y)
    cell = zone.height / float(zone.rows)
    screen = _draw_synthetic_poe2_grid(W, H, true_x, true_y, zone.cols, zone.rows, cell)

    found, is_open = locate_grid_zone(screen, zone)
    assert is_open is True
    assert abs(found.x - true_x) <= max(6, int(cell * 0.12))
    assert abs(found.y - true_y) <= max(6, int(cell * 0.12))
    assert abs(found.width - zone.width) <= max(10, int(zone.width * 0.04))
    assert abs(found.height - zone.height) <= max(10, int(zone.height * 0.04))

    # Plain gameplay noise with no open panel must be rejected
    rng = np.random.default_rng(7)
    noise = rng.integers(60, 150, size=(H, W, 3), dtype=np.uint8)
    _, open_noise = locate_grid_zone(noise, zone)
    assert open_noise is False
    assert is_panel_open(noise, zone) is False


def test_config_auto_rescales_when_resolution_changes(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    # Simulate an old 1080p config saved before screen_w/screen_h existed
    old_cfg = OverlayConfig(zones=OverlayConfig.default_zones_for_resolution(1920, 1080))
    old_cfg.save(cfg_path)

    # Loading on a 2K (2560x1440) monitor must auto-rescale zones & include Expedition
    loaded_2k = OverlayConfig.load(cfg_path, screen_w=2560, screen_h=1440)
    assert loaded_2k.screen_w == 2560
    assert loaded_2k.screen_h == 1440
    ritual_2k = next(z for z in loaded_2k.zones if z.zone_type == "ritual")
    exp_2k = next(z for z in loaded_2k.zones if z.zone_type == "expedition")
    assert ritual_2k.enabled is True
    assert exp_2k.enabled is True
    assert ritual_2k.width == int(round(2560 * 0.3290))
    assert ritual_2k.height == int(round(1440 * 0.4893))

    # Ultrawide 3440x1440 must keep square cells (scaled by height, not stretched by width)
    uw_zones = OverlayConfig.default_zones_for_resolution(3440, 1440)
    ritual_uw = next(z for z in uw_zones if z.zone_type == "ritual")
    assert abs(ritual_uw.cell_width - ritual_uw.cell_height) <= 1.5


def test_soft_divine_chime_wav_is_valid_and_quiet() -> None:
    import io
    import struct
    import wave

    from poe2_overlay.alerts import _build_soft_chime_wav

    wav_bytes = _build_soft_chime_wav(volume=0.16)
    assert wav_bytes.startswith(b"RIFF")
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 22050
        frames = wf.readframes(wf.getnframes())
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    peak = max(abs(s) for s in samples)
    # Soft chime must be clearly audible (> 2000) but never harsh/full-volume (< 7000 out of 32767)
    assert 2000 < peak < 7000

    cfg = OverlayConfig.from_dict({"divine_alert_volume": 0.99})
    assert cfg.divine_alert_volume == pytest.approx(0.45)
    cfg2 = OverlayConfig.from_dict({"divine_alert_volume": 0.22})
    assert cfg2.divine_alert_volume == pytest.approx(0.22)


def test_stash_open_never_triggers_ritual_or_expedition() -> None:
    from poe2_overlay.grid_detector import fast_roi_might_be_dark_panel, is_stash_open_in_screen, locate_grid_zone

    W, H = 2560, 1440
    zones = OverlayConfig.default_zones_for_resolution(W, H)
    stash = next(z for z in zones if z.zone_type == "stash")
    ritual = next(z for z in zones if z.zone_type == "ritual")
    expedition = next(z for z in zones if z.zone_type == "expedition")

    cell = stash.height / float(stash.rows)
    screen = _draw_synthetic_poe2_grid(W, H, stash.x, stash.y, stash.cols, stash.rows, cell)

    assert is_stash_open_in_screen(screen) is True
    _, ritual_open = locate_grid_zone(screen, ritual)
    _, exp_open = locate_grid_zone(screen, expedition)
    assert ritual_open is False
    assert exp_open is False

    # Bright gameplay background must be rejected immediately by fast pre-check
    bright = np.full((300, 300, 3), 120, dtype=np.uint8)
    assert fast_roi_might_be_dark_panel(bright) is False


def test_expedition_runeshape_book_detection_and_ocr(tmp_path: Path) -> None:
    from poe2_overlay.expedition_scanner import (
        expedition_book_rect,
        is_expedition_book_open,
        parse_expedition_row_text,
        scan_expedition_book,
    )

    assert parse_expedition_row_text("Runeshape Combinations") is None
    assert parse_expedition_row_text("Skill Level 20: Rain of Blades") is None
    assert parse_expedition_row_text("1x Greater Chaos Orb") == (1, "Greater Chaos Orb")
    assert parse_expedition_row_text("3x Gemcutter's Prism") == (3, "Gemcutter's Prism")
    assert parse_expedition_row_text("1x Saqawal's Rune of Memory") == (1, "Saqawal's Rune of Memory")

    # Synthetic 2K screen with warm beige parchment book on the far left
    W, H = 2560, 1440
    screen = np.full((H, W, 3), 25, dtype=np.uint8)
    assert is_expedition_book_open(screen) is False

    bx, by, bw, bh = expedition_book_rect(W, H)
    # BGR warm parchment color (B=112, G=134, R=148)
    screen[by : by + bh, bx : bx + bw] = (112, 134, 148)
    assert is_expedition_book_open(screen) is True

    rates = EconomyRates(league="Conquerors of Wraeclast", exalted_per_divine=300.0)
    cat = PriceCatalog(
        league="Conquerors of Wraeclast",
        rates=rates,
        entries=[
            PriceEntry("gc", "Greater Chaos Orb", "Currency", 45.0, 45.0 / 300.0),
            PriceEntry("gp", "Gemcutter's Prism", "Currency", 6.0, 6.0 / 300.0),
            PriceEntry("srm", "Saqawal's Rune of Memory", "Runes", 900.0, 3.0),
        ],
        icon_dir=tmp_path,
    )
    fake_ocr = lambda _: [
        ("Runeshape Combinations", 40, 10, 200, 24),
        ("Skill Level 20: Rain of Blades", 50, 60, 280, 26),
        ("1x Greater Chaos Orb", 80, 120, 220, 26),
        ("3x Gemcutters Prism", 80, 190, 220, 26),
        ("1x Saqawal's Rune of Memory", 60, 260, 260, 26),
    ]
    rz, dets = scan_expedition_book(screen, cat, ocr_fn=fake_ocr)
    assert rz.zone_type == "expedition"
    assert len(dets) == 3
    assert dets[0].entry.name == "Greater Chaos Orb" and dets[0].total_exalted == pytest.approx(45.0)
    assert dets[1].entry.name == "Gemcutter's Prism" and dets[1].stack_size == 3 and dets[1].total_exalted == pytest.approx(18.0)
    assert dets[2].entry.name == "Saqawal's Rune of Memory" and dets[2].total_divine == pytest.approx(3.0)
    # Badges must sit to the right of the parchment book so they never obscure text
    assert all(d.screen_x >= bx + bw for d in dets)


def test_dark_passive_tree_nodes_rejected_by_is_panel_open() -> None:
    import cv2
    from poe2_overlay.grid_detector import is_panel_open, locate_grid_zone

    W, H = 1920, 1080
    # Near-black passive tree backdrop with scattered glowing circular nodes (no continuous grid lines)
    screen = np.full((H, W, 3), 10, dtype=np.uint8)
    rng = np.random.default_rng(123)
    for _ in range(90):
        cx = int(rng.integers(100, W - 100))
        cy = int(rng.integers(100, H - 100))
        cv2.circle(screen, (cx, cy), 14, (70, 85, 110), 2)
    ritual = next(z for z in OverlayConfig.default_zones_for_resolution(W, H) if z.zone_type == "ritual")
    assert is_panel_open(screen, ritual) is False
    assert locate_grid_zone(screen, ritual)[1] is False





