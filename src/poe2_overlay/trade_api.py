"""Live official Path of Exile 2 Trade API client for Unique & Rare interactive and automatic price checks."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import logging
import re
import statistics
import time
import urllib.parse
from pathlib import Path
from typing import Optional

import requests

from .config import default_data_dir
from .models import (
    EconomyRates,
    InteractiveStatOption,
    ParsedClipboardItem,
    TradeListingEntry,
    TradeListingQuote,
)

logger = logging.getLogger(__name__)

TRADE2_BASE = "https://www.pathofexile.com"
TRADE2_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")

# Official PoE 2 Item Class -> Trade2 category filter ID (verified against Exiled-Exchange-2)
_ITEM_CLASS_TO_CATEGORY: dict[str, str] = {
    "gloves": "armour.gloves",
    "guantes": "armour.gloves",
    "boots": "armour.boots",
    "botas": "armour.boots",
    "helmets": "armour.helmet",
    "cascos": "armour.helmet",
    "body armours": "armour.chest",
    "armaduras corporales": "armour.chest",
    "shields": "armour.shield",
    "escudos": "armour.shield",
    "tower shields": "armour.towershield",
    "bucklers": "armour.buckler",
    "foci": "armour.focus",
    "quivers": "armour.quiver",
    "carcajes": "armour.quiver",
    "rings": "accessory.ring",
    "anillos": "accessory.ring",
    "amulets": "accessory.amulet",
    "amuletos": "accessory.amulet",
    "belts": "accessory.belt",
    "cinturones": "accessory.belt",
    "bows": "weapon.bow",
    "arcos": "weapon.bow",
    "crossbows": "weapon.crossbow",
    "ballestas": "weapon.crossbow",
    "wands": "weapon.wand",
    "varitas": "weapon.wand",
    "sceptres": "weapon.sceptre",
    "cetros": "weapon.sceptre",
    "staves": "weapon.staff",
    "báculos": "weapon.staff",
    "quarterstaves": "weapon.warstaff",
    "spears": "weapon.spear",
    "flails": "weapon.flail",
    "one hand maces": "weapon.onemace",
    "two hand maces": "weapon.twomace",
    "one hand swords": "weapon.onesword",
    "two hand swords": "weapon.twosword",
    "one hand axes": "weapon.oneaxe",
    "two hand axes": "weapon.twoaxe",
    "daggers": "weapon.dagger",
    "claws": "weapon.claw",
    "jewels": "jewel",
    "joyas": "jewel",
    "waystones": "map.waystone",
    "tablets": "map.tablet",
    "charms": "flask.charm",
    "life flasks": "flask",
    "mana flasks": "flask",
    "flasks": "flask",
}

_TWO_SOCKET_NATURAL_CLASSES = {
    "body armours",
    "armaduras corporales",
    "bows",
    "arcos",
    "crossbows",
    "ballestas",
    "staves",
    "báculos",
    "quarterstaves",
    "two hand maces",
    "two hand swords",
    "two hand axes",
}

# Valuable Rare mod priority weights (higher = prioritized into default checked Trade2 filters)
_RARE_MOD_PRIORITY: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"to level of all .*skills", re.I), 10.0),
    (re.compile(r"increased cooldown recovery rate", re.I), 9.7),
    (re.compile(r"increased movement speed", re.I), 9.5),
    (re.compile(r"to spirit\b", re.I), 9.2),
    (re.compile(r"can roll .* modifiers", re.I), 9.0),
    (re.compile(r"gain \d+% of .*damage as extra", re.I), 8.9),
    (re.compile(r"increased rarity of items found", re.I), 8.5),
    (re.compile(r"to maximum life", re.I), 8.0),
    (re.compile(r"to maximum energy shield|increased energy shield\b", re.I), 7.8),
    (re.compile(r"to chaos resistance", re.I), 7.6),
    (re.compile(r"to all elemental resistances", re.I), 7.5),
    (re.compile(r"increased energy shield recharge rate", re.I), 7.2),
    (re.compile(r"increased mana regeneration rate", re.I), 7.0),
    (re.compile(r"to (?:fire|cold|lightning) resistance", re.I), 6.8),
    (re.compile(r"increased critical (?:damage bonus|hit chance)", re.I), 6.5),
    (re.compile(r"increased (?:cast|attack) speed", re.I), 6.4),
    (re.compile(r"increased (?:spell|elemental|physical) damage|adds .* damage", re.I), 6.0),
    (re.compile(r"to (?:all attributes|strength|dexterity|intelligence)", re.I), 5.5),
]

_EXPLICIT_FAMILY_GROUPS = ("explicit", "desecrated", "fractured", "crafted")


def _normalize_mod_pattern(text: str) -> str:
    """Convert a concrete mod line like '+85 to maximum Life (implicit)' or '# to ES (Local)' into '# to es'."""
    cleaned = text.replace("\n", " ").strip()
    cleaned = re.sub(
        r"\s*\((?:implicit|enchant|rune|fractured|desecrated|crafted|scourge|augmented|local|global|unscalable)\)\s*",
        " ",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(r"\s*\(max\s+level\s+\d+\)\s*", " ", cleaned, flags=re.I)
    cleaned = _NUM_RE.sub("#", cleaned)
    cleaned = re.sub(r"\+#", "#", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def _clean_mod_display(text: str) -> str:
    return re.sub(
        r"\s*\((?:implicit|implícito|implicito|enchant|encantamiento|rune|runa|fractured|fracturado|desecrated|profanado|crafted|scourge)\)\s*$",
        "",
        text.strip(),
        flags=re.I,
    )


def _extract_mod_numeric_value(text: str) -> Optional[float]:
    cleaned = re.sub(r"\s*\(max\s+level\s+\d+\)\s*", "", text, flags=re.I)
    nums = [float(x) for x in _NUM_RE.findall(cleaned)]
    if not nums:
        return None
    if len(nums) >= 2 and " to " in cleaned.lower():
        return sum(nums[:2]) / 2.0
    return abs(nums[0])


def _short_mod_label(mod: str, max_len: int = 24) -> str:
    """Compact human-readable tag for a mod filter shown on the overlay card."""
    cleaned = _clean_mod_display(mod)
    replacements = [
        ("to Chaos Resistance", "Chaos Res"),
        ("to Fire Resistance", "Fire Res"),
        ("to Cold Resistance", "Cold Res"),
        ("to Lightning Resistance", "Light Res"),
        ("to all Elemental Resistances", "All Res"),
        ("to maximum Life", "Life"),
        ("to maximum Energy Shield", "ES"),
        ("increased Movement Speed", "Move Spd"),
        ("increased Cooldown Recovery Rate", "CDR"),
        ("increased Energy Shield Recharge Rate", "ES Rech"),
        ("increased Rarity of Items found", "Rarity"),
        ("to Level of all ", "+Lv "),
        ("of Fire Damage Converted to Cold Damage", "Fire→Cold"),
        ("Can roll Chronomancy modifiers", "Chronomancy"),
    ]
    for old, new in replacements:
        cleaned = re.sub(re.escape(old), new, cleaned, flags=re.I)
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned


def _extract_weapon_dps(item: ParsedClipboardItem) -> float:
    aps_m = _NUM_RE.search(item.properties.get("Attacks per Second", ""))
    if not aps_m:
        return 0.0
    aps = float(aps_m.group(0))
    total_avg = 0.0
    for key in ("Physical Damage", "Elemental Damage", "Chaos Damage"):
        raw = item.properties.get(key, "")
        for lo, hi in re.findall(r"(\d+)\s*-\s*(\d+)", raw):
            total_avg += (float(lo) + float(hi)) * 0.5
    return total_avg * aps


def extract_item_equipment_values(item: ParsedClipboardItem) -> dict[str, float]:
    """Extract all numeric equipment/item properties available for interactive Trade2 filtering."""
    vals: dict[str, float] = {}

    def _num(prop_key: str) -> float:
        m = _NUM_RE.search(item.properties.get(prop_key, ""))
        return float(m.group(0)) if m else 0.0

    if item.item_level > 0:
        vals["ilvl"] = float(item.item_level)
    if item.quality > 0:
        vals["quality"] = float(item.quality)
    if item.sockets > 0:
        vals["rune_sockets"] = float(item.sockets)

    ar = _num("Armour")
    if ar > 0:
        vals["ar"] = ar
    ev = _num("Evasion Rating")
    if ev > 0:
        vals["ev"] = ev
    es = _num("Energy Shield")
    if es > 0:
        vals["es"] = es
    block = _num("Block chance")
    if block > 0:
        vals["block"] = block
    spirit = _num("Spirit")
    if spirit > 0:
        vals["spirit"] = spirit
    crit = _num("Critical Hit Chance")
    if crit > 0:
        vals["crit"] = crit
    aps = _num("Attacks per Second")
    if aps > 0:
        vals["aps"] = aps

        def _range_avg(prop_key: str) -> float:
            raw = item.properties.get(prop_key, "")
            return sum((float(lo) + float(hi)) * 0.5 for lo, hi in re.findall(r"(\d+)\s*-\s*(\d+)", raw))

        pdps = _range_avg("Physical Damage") * aps
        edps = _range_avg("Elemental Damage") * aps
        cdps = _range_avg("Chaos Damage") * aps
        tot = pdps + edps + cdps
        if tot > 0:
            vals["dps"] = round(tot, 1)
        if pdps > 0:
            vals["pdps"] = round(pdps, 1)
        if edps > 0:
            vals["edps"] = round(edps, 1)

    return vals


def _is_extra_rune_sockets(item: ParsedClipboardItem) -> bool:
    """True when the item has corrupted/extra rune sockets above its natural baseline."""
    if item.sockets <= 1:
        return False
    cls = item.item_class.strip().lower()
    if cls in _TWO_SOCKET_NATURAL_CLASSES:
        return item.sockets >= 3
    return item.sockets >= 2


def _mod_priority(mod: str, mod_kind: str) -> float:
    if mod_kind == "skill":
        return 11.0
    weight = 2.0 if mod_kind in {"desecrated", "fractured"} else 1.0
    for rx, w in _RARE_MOD_PRIORITY:
        if rx.search(mod):
            weight = max(weight, w)
    if mod_kind == "desecrated":
        weight += 0.35
    return weight


def _format_indexed_ago(iso_str: str) -> str:
    """Convert ISO8601 timestamp like '2026-12-25T10:12:00Z' into compact '11h' / '2d' / '5m'."""
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        delta = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
        if delta < 60:
            return f"{int(delta)}s"
        if delta < 3600:
            return f"{int(delta // 60)}m"
        if delta < 86400:
            return f"{int(delta // 3600)}h"
        return f"{int(delta // 86400)}d"
    except Exception:
        return ""


def _summarize_listed_item(item_obj: dict) -> str:
    """Build a short human-readable summary of a listed item (e.g. 'ilvl 84 · 255 ES' or 'Corrupted')."""
    if not isinstance(item_obj, dict):
        return ""
    parts: list[str] = []
    ilvl = item_obj.get("ilvl")
    if ilvl:
        parts.append(f"i{ilvl}")
    for prop in item_obj.get("properties") or []:
        if not isinstance(prop, dict):
            continue
        pname = str(prop.get("name", "")).lower()
        vals = prop.get("values") or []
        if not vals or not isinstance(vals[0], list) or not vals[0]:
            continue
        v0 = str(vals[0][0])
        if "energy shield" in pname:
            parts.append(f"{v0} ES")
        elif pname == "armour":
            parts.append(f"{v0} AR")
        elif "evasion" in pname:
            parts.append(f"{v0} EV")
        elif "spirit" in pname:
            parts.append(f"{v0} Sp")
    for sk in item_obj.get("grantedSkills") or []:
        if isinstance(sk, dict):
            vals = sk.get("values") or []
            if vals and isinstance(vals[0], list) and vals[0]:
                parts.append(str(vals[0][0]))
                break
    if item_obj.get("corrupted"):
        parts.append("Corr")
    return " · ".join(parts[:3])


def _append_stat_filter(
    query_stats: list[dict],
    trade_ids: list[str],
    min_value: Optional[float] = None,
) -> None:
    """Append a single stat ID to the main AND group, or multiple equivalent IDs as a COUNT>=1 group."""
    if not trade_ids:
        return
    val_obj = {"min": min_value} if (min_value is not None and min_value > 0) else None
    if len(trade_ids) == 1:
        f: dict = {"id": trade_ids[0], "disabled": False}
        if val_obj is not None:
            f["value"] = val_obj
        query_stats[0]["filters"].append(f)
    else:
        sub_filters = []
        for sid in trade_ids:
            sf: dict = {"id": sid, "disabled": False}
            if val_obj is not None:
                sf["value"] = dict(val_obj)
            sub_filters.append(sf)
        query_stats.append(
            {
                "type": "count",
                "value": {"min": 1},
                "disabled": False,
                "filters": sub_filters,
            }
        )


class PoE2TradeClient:
    """Queries official pathofexile.com/api/trade2 for live Unique/Rare pricing and interactive filtering."""

    def __init__(self, data_dir: Path | None = None, timeout: float = 5.5) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.cache_dir = self.data_dir / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": TRADE2_UA,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Origin": TRADE2_BASE,
                "Referer": f"{TRADE2_BASE}/trade2/search/poe2/",
            }
        )
        self._stat_map: dict[str, str] = {}
        self._stat_by_group: dict[tuple[str, str], str] = {}
        self._all_ids_by_pattern: dict[str, dict[str, list[str]]] = {}
        self._sig_to_pattern: dict[tuple[int, frozenset[str]], str] = {}
        self._skill_by_name: dict[str, str] = {}
        self._stats_loaded = False
        self._stats_last_attempt_at = 0.0
        self._trade_leagues: list[str] = []
        self._leagues_loaded = False
        self._last_request_at = 0.0
        self._rate_limited_until = 0.0
        self._quote_cache: dict[str, tuple[float, TradeListingQuote]] = {}

    def _ensure_stats_loaded(self) -> None:
        if self._stats_loaded and self._stat_map:
            return
        now = time.monotonic()
        if self._stats_last_attempt_at and (now - self._stats_last_attempt_at) < 5.0:
            return
        self._stats_last_attempt_at = now
        cache_path = self.cache_dir / "trade2_stats.json"

        data = None
        if cache_path.exists():
            try:
                age_days = (time.time() - cache_path.stat().st_mtime) / 86400.0
                if age_days < 7.0:
                    data = json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                data = None

        if data is None:
            try:
                r = self.session.get(f"{TRADE2_BASE}/api/trade2/data/stats", timeout=self.timeout)
                if r.status_code == 200:
                    data = r.json()
                    cache_path.write_text(json.dumps(data), encoding="utf-8")
            except Exception as exc:
                logger.debug("Could not fetch trade2 stats: %s", exc)
                return

        if not isinstance(data, dict):
            return

        self._ingest_stats_payload(data)
        if self._stat_map:
            self._stats_loaded = True

    @staticmethod
    def _pattern_signature(pat: str) -> tuple[int, frozenset[str]]:
        hashes = pat.count("#")
        words = frozenset(w for w in re.findall(r"[a-z]+", pat) if len(w) >= 2)
        return (hashes, words)

    def _ingest_stats_payload(self, data: dict) -> None:
        """Index /api/trade2/data/stats entries by (group, pattern), multi-group map, signature, and skill name."""
        priority = {
            "skill": 0,
            "explicit": 1,
            "desecrated": 2,
            "fractured": 3,
            "implicit": 4,
            "enchant": 5,
            "rune": 6,
            "crafted": 7,
            "pseudo": 8,
        }
        groups = sorted(
            data.get("result", []),
            key=lambda g: priority.get(str(g.get("id", "")).lower(), 9),
        )
        for group in groups:
            gid = str(group.get("id", "")).lower()
            for entry in group.get("entries", []):
                sid = str(entry.get("id", ""))
                txt = str(entry.get("text", ""))
                if not sid or not txt:
                    continue
                entry_group = sid.split(".", 1)[0].lower() if "." in sid else gid
                pat = _normalize_mod_pattern(txt)
                if (entry_group, pat) not in self._stat_by_group:
                    self._stat_by_group[(entry_group, pat)] = sid
                if pat not in self._stat_map:
                    self._stat_map[pat] = sid
                by_grp = self._all_ids_by_pattern.setdefault(pat, {})
                lst = by_grp.setdefault(entry_group, [])
                if sid not in lst:
                    lst.append(sid)
                sig = self._pattern_signature(pat)
                if len(sig[1]) >= 2 and sig not in self._sig_to_pattern:
                    self._sig_to_pattern[sig] = pat
                if entry_group == "skill":
                    m_sk = re.match(r"^(?:grants\s+skill:\s*)?(?:level\s+#\s+)?(.+)$", pat)
                    if m_sk:
                        sk_key = m_sk.group(1).strip()
                        if sk_key and sk_key not in self._skill_by_name:
                            self._skill_by_name[sk_key] = sid

    def _ensure_leagues_loaded(self) -> None:
        if self._leagues_loaded:
            return
        self._leagues_loaded = True
        cache_path = self.cache_dir / "trade2_leagues.json"
        data = None
        if cache_path.exists():
            try:
                age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
                if age_hours < 6.0:
                    data = json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                data = None
        if data is None:
            try:
                r = self.session.get(f"{TRADE2_BASE}/api/trade2/data/leagues", timeout=self.timeout)
                if r.status_code == 200:
                    data = r.json()
                    cache_path.write_text(json.dumps(data), encoding="utf-8")
            except Exception as exc:
                logger.debug("Could not fetch trade2 leagues: %s", exc)
                return
        if isinstance(data, dict):
            self._trade_leagues = [
                str(row.get("id", ""))
                for row in data.get("result", [])
                if isinstance(row, dict) and row.get("id")
            ]

    def _resolve_trade_league(self, league: str) -> str:
        """Match a poe.ninja/config league name to the exact Trade2 league ID when available."""
        self._ensure_leagues_loaded()
        if not self._trade_leagues:
            return league
        low = league.strip().lower()
        for lid in self._trade_leagues:
            if lid.lower() == low:
                return lid
        for lid in self._trade_leagues:
            if low in lid.lower() or lid.lower() in low:
                return lid
        return league

    def _lookup_stat_id(self, mod_text: str, preferred_group: str = "explicit") -> Optional[str]:
        pat = _normalize_mod_pattern(mod_text)
        sid = self._stat_by_group.get((preferred_group, pat))
        if sid:
            return sid
        return self._stat_map.get(pat)

    def _lookup_trade_ids(self, mod_text: str, mod_kind: str) -> list[str]:
        """Return 1 or more Trade2 stat IDs for a mod, handling multi-group, negated, and signature fallbacks."""
        pat = _normalize_mod_pattern(mod_text)
        by_grp = self._all_ids_by_pattern.get(pat)

        if by_grp is None:
            # Try negated wording equivalents ("reduced" <-> "increased", "less" <-> "more")
            for a, b in (("reduced", "increased"), ("increased", "reduced"), ("less", "more"), ("more", "less")):
                if a in pat:
                    alt = pat.replace(a, b, 1)
                    if alt in self._all_ids_by_pattern:
                        by_grp = self._all_ids_by_pattern[alt]
                        break

        if by_grp is None and pat.startswith("bonded: "):
            alt = pat[len("bonded: ") :].strip()
            by_grp = self._all_ids_by_pattern.get(alt)

        if by_grp is None:
            # Exact word-bag + placeholder count fallback (handles minor punctuation/order quirks)
            sig = self._pattern_signature(pat)
            alt_pat = self._sig_to_pattern.get(sig)
            if alt_pat:
                by_grp = self._all_ids_by_pattern.get(alt_pat)

        if by_grp:
            out: list[str] = []
            if mod_kind in _EXPLICIT_FAMILY_GROUPS:
                for g in _EXPLICIT_FAMILY_GROUPS:
                    for sid in by_grp.get(g, []):
                        if sid not in out:
                            out.append(sid)
                if out:
                    return out
            if mod_kind in by_grp:
                return list(by_grp[mod_kind])
            for g in ("implicit", "rune", "enchant", "explicit", "desecrated", "fractured"):
                if g in by_grp:
                    return list(by_grp[g])
            for lst in by_grp.values():
                if lst:
                    return list(lst)

        sid = self._lookup_stat_id(mod_text, preferred_group=mod_kind)
        return [sid] if sid else []

    def _lookup_skill_stat_id(self, skill_name: str) -> Optional[str]:
        low = re.sub(r"\s+", " ", skill_name).strip().lower()
        if low in self._skill_by_name:
            return self._skill_by_name[low]
        for candidate in (
            f"grants skill: level # {low}",
            f"grants skill: {low}",
            f"level # {low}",
        ):
            sid = self._stat_by_group.get(("skill", candidate)) or self._stat_map.get(candidate)
            if sid:
                return sid
        return None

    def extract_interactive_stats(self, item: ParsedClipboardItem) -> list[InteractiveStatOption]:
        """Extract every mod on the item as a selectable InteractiveStatOption with smart defaults."""
        self._ensure_stats_loaded()
        options: list[InteractiveStatOption] = []

        # 1. Granted skills
        for sk_name, sk_lvl in item.granted_skills:
            sid = self._lookup_skill_stat_id(sk_name)
            txt = f"Grants Skill: Level {sk_lvl} {sk_name}" if sk_lvl > 0 else f"Grants Skill: {sk_name}"
            options.append(
                InteractiveStatOption(
                    mod_text=txt,
                    mod_kind="skill",
                    trade_ids=[sid] if sid else [],
                    rolled_value=float(sk_lvl) if sk_lvl > 0 else None,
                    min_value=float(sk_lvl) if sk_lvl > 0 else None,
                    checked=bool(sid),
                    priority=11.0,
                )
            )

        # 2. All other mods in natural item order
        ordered_mods: list[tuple[str, str]] = (
            [(m, "implicit") for m in item.implicit_mods]
            + [(m, "enchant") for m in item.enchant_mods]
            + [(m, "rune") for m in item.rune_mods]
            + [(m, "fractured") for m in item.fractured_mods]
            + [(m, "desecrated") for m in item.desecrated_mods]
            + [(m, "explicit") for m in item.explicit_mods]
        )

        for raw_mod, kind in ordered_mods:
            clean_txt = _clean_mod_display(raw_mod)
            if not clean_txt:
                continue
            trade_ids = self._lookup_trade_ids(raw_mod, kind)
            val = _extract_mod_numeric_value(raw_mod)
            default_min: Optional[float] = None
            if val is not None and val >= 1.0:
                default_min = float(int(val)) if val <= 4 else float(max(1, int(round(val * 0.85))))
            prio = _mod_priority(clean_txt, kind)
            options.append(
                InteractiveStatOption(
                    mod_text=clean_txt,
                    mod_kind=kind,
                    trade_ids=trade_ids,
                    rolled_value=val,
                    min_value=default_min,
                    checked=False,
                    priority=prio,
                )
            )

        # Smart default pre-checked selection:
        if item.rarity == "Unique":
            # Granted skills already checked; also check corrupted implicits if mapped
            if item.corrupted:
                for opt in options:
                    if opt.mod_kind == "implicit" and opt.trade_ids:
                        opt.checked = True
        else:
            # For Rares/Magic: pre-check ONLY the top 2 highest-priority mapped stats
            # (e.g. 35% Movement Speed + 26% Cooldown Recovery Rate on Foe Tread!)
            mapped = [opt for opt in options if opt.trade_ids and opt.mod_kind != "skill"]
            mapped.sort(key=lambda o: o.priority, reverse=True)
            for opt in mapped[:2]:
                opt.checked = True

        return options

    def build_custom_payload(
        self,
        item: ParsedClipboardItem,
        selected_stats: list[InteractiveStatOption],
        status_option: str = "securable",
        use_base_type: bool = False,
        min_ilvl: Optional[int] = None,
        min_sockets: Optional[int] = None,
        min_es: Optional[int] = None,
        min_dps: Optional[int] = None,
        min_ar: Optional[int] = None,
        min_ev: Optional[int] = None,
        corrupted_filter: Optional[str] = None,
        equip_filters: Optional[dict[str, float]] = None,
    ) -> tuple[dict, list[str]]:
        """Build an exact Trade2 query from user-selected checkboxes in the interactive popup."""
        query: dict = {
            "status": {"option": status_option},
            "stats": [{"type": "and", "filters": []}],
            "filters": {
                "trade_filters": {"filters": {"collapse": {"option": "true"}}},
            },
        }
        labels: list[str] = []

        if item.rarity == "Unique" and item.name:
            query["name"] = item.name
            if item.base_type and item.base_type != item.name:
                query["type"] = item.base_type
        else:
            cat_id = _ITEM_CLASS_TO_CATEGORY.get(item.item_class.strip().lower(), "")
            if use_base_type and item.base_type:
                query["type"] = item.base_type
                labels.append(item.base_type)
            elif cat_id:
                query["filters"].setdefault("type_filters", {"filters": {}})["filters"]["category"] = {
                    "option": cat_id
                }
            elif item.base_type:
                query["type"] = item.base_type

        ef: dict[str, float] = dict(equip_filters or {})
        if min_ilvl and min_ilvl > 0 and "ilvl" not in ef:
            ef["ilvl"] = float(min_ilvl)
        if min_sockets and min_sockets > 0 and "rune_sockets" not in ef:
            ef["rune_sockets"] = float(min_sockets)
        if min_es and min_es > 0 and "es" not in ef:
            ef["es"] = float(min_es)
        if min_dps and min_dps > 0 and "dps" not in ef:
            ef["dps"] = float(min_dps)
        if min_ar and min_ar > 0 and "ar" not in ef:
            ef["ar"] = float(min_ar)
        if min_ev and min_ev > 0 and "ev" not in ef:
            ef["ev"] = float(min_ev)

        if ef.get("ilvl", 0) > 0:
            v = int(round(ef["ilvl"]))
            query["filters"].setdefault("type_filters", {"filters": {}})["filters"]["ilvl"] = {"min": v}
            labels.append(f"i{v}+")
        if ef.get("quality", 0) > 0:
            v = int(round(ef["quality"]))
            query["filters"].setdefault("type_filters", {"filters": {}})["filters"]["quality"] = {"min": v}
            labels.append(f"Q{v}%+")

        equip_map = [
            ("rune_sockets", "Sock", True),
            ("ar", "AR", True),
            ("ev", "EV", True),
            ("es", "ES", True),
            ("block", "Blk", True),
            ("spirit", "Sp", True),
            ("dps", "DPS", True),
            ("pdps", "pDPS", True),
            ("edps", "eDPS", True),
            ("crit", "Crit", False),
            ("aps", "APS", False),
        ]
        for key, short_lbl, is_int in equip_map:
            raw_v = ef.get(key, 0.0)
            if raw_v and raw_v > 0:
                val = int(round(raw_v)) if is_int else round(float(raw_v), 2)
                query["filters"].setdefault("equipment_filters", {"filters": {}})["filters"][key] = {"min": val}
                labels.append(f"{val}+ {short_lbl}")

        if corrupted_filter in {"true", "false"}:
            query["filters"].setdefault("misc_filters", {"filters": {}})["filters"]["corrupted"] = {
                "option": corrupted_filter
            }
            if corrupted_filter == "true":
                labels.append("Corrupted")
            elif corrupted_filter == "false":
                labels.append("No corrupto")

        for opt in selected_stats:
            if not opt.checked or not opt.trade_ids:
                continue
            min_v = int(round(opt.min_value)) if (opt.min_value is not None and opt.min_value > 0) else None
            _append_stat_filter(query["stats"], opt.trade_ids, min_v)
            if opt.mod_kind == "skill":
                labels.append(opt.mod_text.replace("Grants Skill: ", "").replace("Level ", "Lv"))
            else:
                labels.append(_short_mod_label(opt.mod_text, max_len=20))

        return {"query": query, "sort": {"price": "asc"}}, labels

    def _build_unique_candidates(
        self,
        item: ParsedClipboardItem,
        status_option: str = "securable",
    ) -> list[tuple[dict, list[str]]]:
        """Return progressively relaxed Trade2 queries for a Unique item."""
        base_query: dict = {
            "status": {"option": status_option},
            "stats": [{"type": "and", "filters": []}],
            "filters": {
                "trade_filters": {"filters": {"collapse": {"option": "true"}}},
            },
        }
        if item.name:
            base_query["name"] = item.name
        if item.base_type and item.base_type != item.name:
            base_query["type"] = item.base_type

        skill_entries: list[tuple[list[str], Optional[int], str]] = []
        for sk_name, sk_lvl in item.granted_skills:
            sid = self._lookup_skill_stat_id(sk_name)
            if not sid:
                continue
            lbl = f"Lv{sk_lvl}+ {sk_name}" if sk_lvl > 0 else sk_name
            skill_entries.append(([sid], sk_lvl if sk_lvl > 0 else None, lbl))

        extra_sockets = _is_extra_rune_sockets(item)
        socket_label = f"{item.sockets} Sockets" if extra_sockets else ""

        corrupted_imp_entries: list[tuple[list[str], Optional[int], str]] = []
        if item.corrupted and item.implicit_mods:
            for mod in item.implicit_mods:
                ids = self._lookup_trade_ids(mod, "implicit")
                if not ids:
                    continue
                val = _extract_mod_numeric_value(mod)
                min_v = (int(val) if val <= 3 else max(1, int(round(val * 0.85)))) if (val and val >= 1.0) else None
                corrupted_imp_entries.append((ids, min_v, _short_mod_label(mod)))
                if len(corrupted_imp_entries) >= 2:
                    break

        def _make_payload(
            use_skills: bool,
            use_sockets: bool,
            use_corrupted_implicits: bool,
            corrupted_opt: Optional[str],
            extra_note: str = "",
        ) -> tuple[dict, list[str]]:
            q = copy.deepcopy(base_query)
            labels: list[str] = []
            if use_skills and skill_entries:
                for ids, min_v, lbl in skill_entries:
                    _append_stat_filter(q["stats"], ids, min_v)
                    labels.append(lbl)
            if use_sockets and extra_sockets:
                q["filters"].setdefault("equipment_filters", {"filters": {}})["filters"]["rune_sockets"] = {
                    "min": item.sockets
                }
                labels.append(socket_label)
            if use_corrupted_implicits and corrupted_imp_entries:
                for ids, min_v, lbl in corrupted_imp_entries:
                    _append_stat_filter(q["stats"], ids, min_v)
                    labels.append(lbl)
            if corrupted_opt is not None:
                q["filters"].setdefault("misc_filters", {"filters": {}})["filters"]["corrupted"] = {
                    "option": corrupted_opt
                }
                if corrupted_opt == "true":
                    labels.append("Corrupted")
            if extra_note:
                labels.append(extra_note)
            return {"query": q, "sort": {"price": "asc"}}, labels

        candidates: list[tuple[dict, list[str]]] = []
        seen_keys: set[str] = set()

        def _add(cand: tuple[dict, list[str]]) -> None:
            key = json.dumps(cand[0], sort_keys=True)
            if key not in seen_keys:
                seen_keys.add(key)
                candidates.append(cand)

        if item.corrupted:
            if skill_entries or extra_sockets or corrupted_imp_entries:
                _add(_make_payload(True, True, True, "true"))
            if skill_entries and extra_sockets:
                _add(_make_payload(True, True, False, None))
            if skill_entries:
                _add(_make_payload(True, False, False, None))
            elif extra_sockets:
                _add(_make_payload(False, True, False, None))
            _add(_make_payload(False, False, False, "true"))
            _add(_make_payload(False, False, False, None, extra_note="Sin filtro exacto (base)"))
        else:
            if skill_entries or extra_sockets:
                _add(_make_payload(True, True, False, "false"))
                if skill_entries:
                    _add(_make_payload(True, False, False, None))
            _add(_make_payload(False, False, False, "false"))
            _add(_make_payload(False, False, False, None))

        return candidates

    def _build_rare_candidates(
        self,
        item: ParsedClipboardItem,
        status_option: str = "securable",
    ) -> list[tuple[dict, list[str]]]:
        """Return progressively relaxed Trade2 queries for a Rare item, prioritizing top 2-3 high-value mods."""
        cat_id = _ITEM_CLASS_TO_CATEGORY.get(item.item_class.strip().lower(), "")

        scored_mods: list[tuple[float, list[str], str, Optional[float]]] = []
        mod_pool: list[tuple[str, str]] = (
            [(m, "desecrated") for m in item.desecrated_mods]
            + [(m, "fractured") for m in item.fractured_mods]
            + [(m, "explicit") for m in item.explicit_mods]
            + [(m, "implicit") for m in item.implicit_mods]
            + [(m, "rune") for m in item.rune_mods]
        )
        seen_pats: set[str] = set()
        for mod, grp in mod_pool:
            pat = _normalize_mod_pattern(mod)
            if pat in seen_pats:
                continue
            ids = self._lookup_trade_ids(mod, grp)
            if not ids:
                continue
            seen_pats.add(pat)
            weight = _mod_priority(mod, grp)
            val = _extract_mod_numeric_value(mod)
            scored_mods.append((weight, ids, mod, val))
        scored_mods.sort(key=lambda x: x[0], reverse=True)

        es_val = 0.0
        es_m = _NUM_RE.search(item.properties.get("Energy Shield", ""))
        if es_m:
            es_val = float(es_m.group(0))
        dps_val = _extract_weapon_dps(item)

        def _make_rare(max_mods: int, ratio: float, include_equip: bool) -> tuple[dict, list[str]]:
            query: dict = {
                "status": {"option": status_option},
                "stats": [{"type": "and", "filters": []}],
                "filters": {
                    "trade_filters": {"filters": {"collapse": {"option": "true"}}},
                },
            }
            labels: list[str] = []
            if cat_id:
                query["filters"].setdefault("type_filters", {"filters": {}})["filters"]["category"] = {
                    "option": cat_id
                }
            elif item.base_type:
                query["type"] = item.base_type

            if include_equip:
                if dps_val >= 300:
                    min_dps = int(round(dps_val * 0.85))
                    query["filters"].setdefault("equipment_filters", {"filters": {}})["filters"]["dps"] = {
                        "min": min_dps
                    }
                    labels.append(f"{min_dps}+ DPS")
                if es_val >= 250:
                    min_es = int(round(es_val * 0.85))
                    query["filters"].setdefault("equipment_filters", {"filters": {}})["filters"]["es"] = {
                        "min": min_es
                    }
                    labels.append(f"{min_es}+ ES")
                if _is_extra_rune_sockets(item):
                    query["filters"].setdefault("equipment_filters", {"filters": {}})["filters"]["rune_sockets"] = {
                        "min": item.sockets
                    }
                    labels.append(f"{item.sockets} Sockets")

            for _w, ids, mod, val in scored_mods[:max_mods]:
                min_v = (
                    (int(val) if val <= 4 else max(1, int(round(val * ratio))))
                    if (val is not None and val >= 1.0)
                    else None
                )
                _append_stat_filter(query["stats"], ids, min_v)
                labels.append(_short_mod_label(mod, max_len=20))
            return {"query": query, "sort": {"price": "asc"}}, labels

        cands: list[tuple[dict, list[str]]] = []
        if scored_mods:
            cands.append(_make_rare(3, 0.80, True))
            if len(scored_mods) >= 2:
                cands.append(_make_rare(2, 0.80, False))
        else:
            cands.append(_make_rare(0, 0.80, True))
        return cands

    def build_search_candidates(
        self,
        item: ParsedClipboardItem,
        status_option: str = "securable",
    ) -> list[tuple[dict, list[str]]]:
        """Build ordered (strict -> relaxed) Trade2 search payloads + human-readable filter labels."""
        self._ensure_stats_loaded()
        if item.rarity == "Unique":
            return self._build_unique_candidates(item, status_option=status_option)
        return self._build_rare_candidates(item, status_option=status_option)

    def build_search_payload(self, item: ParsedClipboardItem) -> dict:
        """Build the primary (strictest) PoE 2 Trade API search payload for a Unique or Rare item."""
        cands = self.build_search_candidates(item, status_option="securable")
        return cands[0][0]

    def build_prefiltered_url(self, item: ParsedClipboardItem, league: str, payload: Optional[dict] = None) -> str:
        """Build a browser URL with pre-filled ?q= JSON so 1-click Trade2 opens the exact filters."""
        league_q = urllib.parse.quote(league)
        base = f"{TRADE2_BASE}/trade2/search/poe2/{league_q}"
        try:
            p = payload if payload is not None else self.build_search_payload(item)
            q_json = json.dumps(p, separators=(",", ":"))
            encoded = urllib.parse.quote(q_json, safe="")
            full = f"{base}?q={encoded}"
            return full if len(full) <= 1850 else base
        except Exception:
            return base

    def _post_search(self, league_q: str, payload: dict) -> tuple[Optional[dict], str]:
        """Execute POST search against Trade2 API with polite pacing and automatic path fallback."""
        now = time.monotonic()
        if now < self._rate_limited_until:
            return None, "rate limit"
        elapsed = now - self._last_request_at
        if elapsed < 0.30:
            time.sleep(0.30 - elapsed)
        self._last_request_at = time.monotonic()

        endpoints = [
            f"{TRADE2_BASE}/api/trade2/search/poe2/{league_q}",
            f"{TRADE2_BASE}/api/trade2/search/{league_q}",
        ]
        last_err = ""
        for idx, ep in enumerate(endpoints):
            try:
                r = self.session.post(ep, json=payload, timeout=self.timeout)
            except requests.Timeout:
                return None, "timeout"
            except Exception as exc:
                logger.debug("Trade2 POST failed: %s", exc)
                return None, "sin conexión"

            if r.status_code == 200:
                try:
                    return r.json(), ""
                except Exception:
                    return None, "respuesta inválida"
            if r.status_code == 429:
                retry_after = float(r.headers.get("Retry-After", "4") or "4")
                self._rate_limited_until = time.monotonic() + min(15.0, max(2.0, retry_after))
                return None, "rate limit (espera unos seg)"
            if r.status_code == 403:
                return None, "HTTP 403 (bloqueado)"
            if r.status_code in (400, 404) and idx == 0:
                last_err = f"HTTP {r.status_code}"
                continue
            return None, f"HTTP {r.status_code}"

        return None, last_err or "error API"

    def _fetch_listings_for_query(
        self,
        qid: str,
        result_ids: list[str],
        total: int,
        labels: list[str],
        status_opt: str,
        search_url: str,
        rates: EconomyRates,
    ) -> TradeListingQuote:
        """Fetch top 10 cheapest listings and build full TradeListingQuote with TradeListingEntry rows."""
        top_ids = ",".join(result_ids[:10])
        try:
            fr = self.session.get(
                f"{TRADE2_BASE}/api/trade2/fetch/{top_ids}",
                params={"query": qid, "realm": "poe2"},
                timeout=self.timeout,
            )
            if fr.status_code != 200:
                return TradeListingQuote(
                    total_matches=total,
                    applied_filters=labels,
                    status_option=status_opt,
                    search_url=search_url,
                    query_id=qid,
                    error_reason=f"fetch HTTP {fr.status_code}",
                )
            fdata = fr.json()
        except Exception as exc:
            logger.debug("Trade2 fetch failed: %s", exc)
            return TradeListingQuote(
                total_matches=total,
                applied_filters=labels,
                status_option=status_opt,
                search_url=search_url,
                query_id=qid,
                error_reason="error al leer ofertas",
            )

        ex_values: list[float] = []
        samples: list[str] = []
        listing_rows: list[TradeListingEntry] = []
        seen_accounts: set[str] = set()

        for row in fdata.get("result", []):
            if not isinstance(row, dict):
                continue
            listing = row.get("listing") or {}
            acct_obj = listing.get("account") or {}
            acct = str(acct_obj.get("name") or "")
            acct_low = acct.lower()
            if acct_low and acct_low in seen_accounts:
                continue
            price = listing.get("price") or {}
            amount = price.get("amount")
            currency = str(price.get("currency", "")).lower()
            if not amount or float(amount) <= 0:
                continue
            amt = float(amount)
            ex_v = self._to_exalted(amt, currency, rates)
            if ex_v is not None and ex_v > 0:
                if acct_low:
                    seen_accounts.add(acct_low)
                ex_values.append(ex_v)
                short_c = {"divine": "d", "exalted": "ex", "chaos": "c", "mirror": "mir"}.get(currency, currency)
                plbl = f"{amt:g}{short_c}"
                if len(samples) < 4:
                    samples.append(plbl)
                listing_rows.append(
                    TradeListingEntry(
                        price_amount=amt,
                        price_currency=currency,
                        price_label=plbl,
                        exalted_value=ex_v,
                        account_name=acct,
                        indexed_ago=_format_indexed_ago(str(listing.get("indexed") or "")),
                        is_instant_buyout=(status_opt == "securable" or bool(listing.get("fee"))),
                        item_summary=_summarize_listed_item(row.get("item") or {}),
                    )
                )

        if not ex_values:
            return TradeListingQuote(
                total_matches=total,
                applied_filters=labels,
                status_option=status_opt,
                search_url=search_url,
                query_id=qid,
            )

        clean = sorted(ex_values)
        if len(clean) >= 6:
            trimmed = clean[2:7]
        elif len(clean) >= 4:
            trimmed = clean[1:]
        else:
            trimmed = clean

        return TradeListingQuote(
            total_matches=total,
            median_exalted=float(statistics.median(trimmed)),
            min_exalted=float(trimmed[0]),
            max_exalted=float(trimmed[-1]),
            sample_prices=samples,
            listings=listing_rows,
            applied_filters=labels,
            status_option=status_opt,
            search_url=search_url,
            query_id=qid,
        )

    def search_custom_filters(
        self,
        item: ParsedClipboardItem,
        selected_stats: list[InteractiveStatOption],
        league: str,
        rates: EconomyRates,
        status_option: str = "securable",
        use_base_type: bool = False,
        min_ilvl: Optional[int] = None,
        min_sockets: Optional[int] = None,
        min_es: Optional[int] = None,
        min_dps: Optional[int] = None,
        min_ar: Optional[int] = None,
        min_ev: Optional[int] = None,
        corrupted_filter: Optional[str] = None,
        equip_filters: Optional[dict[str, float]] = None,
    ) -> TradeListingQuote:
        """Execute an exact live Trade2 search for the user's selected checkboxes in the interactive popup."""
        self._ensure_stats_loaded()
        resolved_league = self._resolve_trade_league(league)
        league_q = urllib.parse.quote(resolved_league)

        payload, labels = self.build_custom_payload(
            item=item,
            selected_stats=selected_stats,
            status_option=status_option,
            use_base_type=use_base_type,
            min_ilvl=min_ilvl,
            min_sockets=min_sockets,
            min_es=min_es,
            min_dps=min_dps,
            min_ar=min_ar,
            min_ev=min_ev,
            corrupted_filter=corrupted_filter,
            equip_filters=equip_filters,
        )
        cache_key = resolved_league + "::" + json.dumps(payload, sort_keys=True)
        cached = self._quote_cache.get(cache_key)
        if cached is not None and (time.monotonic() - cached[0]) < 45.0:
            return cached[1]

        fallback_url = self.build_prefiltered_url(item, resolved_league, payload=payload)

        sdata, err = self._post_search(league_q, payload)
        actual_status = status_option

        # If Instant Buyout returned 0 results, automatically check Online ("available")
        if not err and isinstance(sdata, dict) and not (sdata.get("result") or []) and status_option == "securable":
            avail_payload = copy.deepcopy(payload)
            avail_payload["query"]["status"] = {"option": "available"}
            sdata2, err2 = self._post_search(league_q, avail_payload)
            if not err2 and isinstance(sdata2, dict) and (sdata2.get("result") or []):
                sdata = sdata2
                actual_status = "available"

        if err or not isinstance(sdata, dict):
            return TradeListingQuote(
                total_matches=0,
                applied_filters=labels,
                status_option=actual_status,
                search_url=fallback_url,
                error_reason=err or "sin respuesta",
            )

        qid = str(sdata.get("id", ""))
        result_ids = [str(x) for x in (sdata.get("result") or [])]
        total = int(sdata.get("total", 0) or 0)
        search_url = f"{TRADE2_BASE}/trade2/search/poe2/{league_q}/{qid}" if qid else fallback_url

        if not qid or not result_ids:
            return TradeListingQuote(
                total_matches=total,
                applied_filters=labels,
                status_option=actual_status,
                search_url=search_url,
                query_id=qid,
                error_reason="0 ofertas con esos filtros",
            )

        quote = self._fetch_listings_for_query(
            qid=qid,
            result_ids=result_ids,
            total=total,
            labels=labels,
            status_opt=actual_status,
            search_url=search_url,
            rates=rates,
        )
        if quote.median_exalted is not None:
            self._quote_cache[cache_key] = (time.monotonic(), quote)
        return quote

    def search_item_prices(
        self,
        item: ParsedClipboardItem,
        league: str,
        rates: EconomyRates,
    ) -> Optional[TradeListingQuote]:
        """Execute automatic live Trade2 search with smart tier relaxation + buyout preference."""
        cache_key = f"auto::{league}::{item.raw_text}"
        cached = self._quote_cache.get(cache_key)
        if cached is not None and (time.monotonic() - cached[0]) < 45.0:
            return cached[1]

        resolved_league = self._resolve_trade_league(league)
        league_q = urllib.parse.quote(resolved_league)
        fallback_url = self.build_prefiltered_url(item, resolved_league)

        sec_cands = self.build_search_candidates(item, status_option="securable")
        search_plan: list[tuple[dict, list[str], str]] = []
        if sec_cands:
            search_plan.append((sec_cands[0][0], sec_cands[0][1], "securable"))
            if len(sec_cands) >= 2:
                search_plan.append((sec_cands[1][0], sec_cands[1][1], "securable"))
            core_idx = 1 if (len(sec_cands) >= 2 and item.granted_skills) else 0
            avail_payload = copy.deepcopy(sec_cands[core_idx][0])
            avail_payload["query"]["status"] = {"option": "available"}
            search_plan.append((avail_payload, sec_cands[core_idx][1], "available"))
            if len(sec_cands) >= 3:
                search_plan.append((sec_cands[2][0], sec_cands[2][1], "securable"))

        best_qid = ""
        best_result_ids: list[str] = []
        best_total = 0
        best_labels: list[str] = sec_cands[0][1] if sec_cands else []
        best_status = "securable"
        last_error = ""

        for payload, labels, status_opt in search_plan[:4]:
            sdata, err = self._post_search(league_q, payload)
            if err:
                last_error = err
                if "403" in err or "rate limit" in err or "sin conexión" in err or "timeout" in err:
                    break
                continue
            if not isinstance(sdata, dict):
                continue

            qid = str(sdata.get("id", ""))
            result_ids = sdata.get("result", []) or []
            total = int(sdata.get("total", 0) or 0)
            if qid and result_ids:
                best_qid = qid
                best_result_ids = [str(x) for x in result_ids]
                best_total = total
                best_labels = labels
                best_status = status_opt
                break
            elif qid and not best_qid:
                best_qid = qid
                best_labels = labels
                best_status = status_opt

        search_url = (
            f"{TRADE2_BASE}/trade2/search/poe2/{league_q}/{best_qid}"
            if best_qid
            else fallback_url
        )

        if not best_qid or not best_result_ids:
            return TradeListingQuote(
                total_matches=best_total,
                applied_filters=best_labels,
                status_option=best_status,
                search_url=search_url,
                query_id=best_qid,
                error_reason=last_error or "sin ofertas",
            )

        quote = self._fetch_listings_for_query(
            qid=best_qid,
            result_ids=best_result_ids,
            total=best_total,
            labels=best_labels,
            status_opt=best_status,
            search_url=search_url,
            rates=rates,
        )
        if quote.median_exalted is not None:
            self._quote_cache[cache_key] = (time.monotonic(), quote)
        return quote

    @staticmethod
    def _to_exalted(amount: float, currency: str, rates: EconomyRates) -> Optional[float]:
        if currency in {"exalted", "ex"}:
            return amount
        if currency in {"divine", "div"}:
            return amount * max(1.0, rates.exalted_per_divine)
        if currency in {"chaos", "c"}:
            ex_per_ch = rates.exalted_per_divine / max(1.0, rates.chaos_per_divine)
            return amount * ex_per_ch
        if currency in {"mirror", "mir"}:
            div_per_mir = rates.divine_per_mirror if rates.divine_per_mirror >= 50.0 else 1500.0
            return amount * max(1.0, rates.exalted_per_divine) * div_per_mir
        if currency in {"annul", "annulment"}:
            return amount * max(5.0, rates.exalted_per_divine * 0.15)
        if currency in {"vaal", "chance"}:
            return amount * 3.0
        if currency in {"alch", "alchemy", "regal"}:
            return amount * 1.0
        return None
