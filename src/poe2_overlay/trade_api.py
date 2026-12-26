"""Live official Path of Exile 2 Trade API client for Unique & Rare hover price checks."""

from __future__ import annotations

import copy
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
from .models import EconomyRates, ParsedClipboardItem, TradeListingQuote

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

# Valuable Rare mod priority weights (higher = prioritized into Trade2 stat filters)
_RARE_MOD_PRIORITY: list[tuple[re.Pattern[str], float]] = [
    (re.compile(r"to level of all .*skills", re.I), 10.0),
    (re.compile(r"increased movement speed", re.I), 9.5),
    (re.compile(r"to spirit\b", re.I), 9.0),
    (re.compile(r"increased rarity of items found", re.I), 8.5),
    (re.compile(r"to maximum life", re.I), 8.0),
    (re.compile(r"to maximum energy shield|increased energy shield", re.I), 7.8),
    (re.compile(r"to chaos resistance", re.I), 7.6),
    (re.compile(r"to all elemental resistances", re.I), 7.5),
    (re.compile(r"to (?:fire|cold|lightning) resistance", re.I), 6.8),
    (re.compile(r"increased critical (?:damage bonus|hit chance)", re.I), 6.5),
    (re.compile(r"increased (?:cast|attack) speed", re.I), 6.4),
    (re.compile(r"increased (?:spell|elemental|physical) damage|adds .* damage", re.I), 6.0),
    (re.compile(r"to (?:all attributes|strength|dexterity|intelligence)", re.I), 5.5),
]


def _normalize_mod_pattern(text: str) -> str:
    """Convert a concrete mod line like '+85 to maximum Life (implicit)' into '# to maximum life'."""
    cleaned = re.sub(
        r"\s*\((?:implicit|enchant|rune|fractured|desecrated|crafted|scourge|augmented)\)\s*$",
        "",
        text.strip(),
        flags=re.I,
    )
    cleaned = re.sub(r"\s*\(max\s+level\s+\d+\)\s*", "", cleaned, flags=re.I)
    cleaned = _NUM_RE.sub("#", cleaned)
    cleaned = re.sub(r"\+#", "#", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def _extract_mod_numeric_value(text: str) -> Optional[float]:
    cleaned = re.sub(r"\s*\(max\s+level\s+\d+\)\s*", "", text, flags=re.I)
    nums = [float(x) for x in _NUM_RE.findall(cleaned)]
    if not nums:
        return None
    # For range mods like "Adds 12 to 24 Fire Damage", use the average
    if len(nums) >= 2 and " to " in cleaned.lower():
        return sum(nums[:2]) / 2.0
    return abs(nums[0])


def _short_mod_label(mod: str, max_len: int = 24) -> str:
    """Compact human-readable tag for a mod filter shown on the overlay card."""
    cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", mod.strip())
    replacements = [
        ("to Chaos Resistance", "Chaos Res"),
        ("to Fire Resistance", "Fire Res"),
        ("to Cold Resistance", "Cold Res"),
        ("to Lightning Resistance", "Light Res"),
        ("to all Elemental Resistances", "All Res"),
        ("to maximum Life", "Life"),
        ("to maximum Energy Shield", "ES"),
        ("increased Movement Speed", "Move Spd"),
        ("increased Rarity of Items found", "Rarity"),
        ("to Level of all ", "+Lv "),
        ("of Fire Damage Converted to Cold Damage", "Fire→Cold"),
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


def _is_extra_rune_sockets(item: ParsedClipboardItem) -> bool:
    """True when the item has corrupted/extra rune sockets above its natural baseline."""
    if item.sockets <= 1:
        return False
    cls = item.item_class.strip().lower()
    if cls in _TWO_SOCKET_NATURAL_CLASSES:
        return item.sockets >= 3
    return item.sockets >= 2


class PoE2TradeClient:
    """Queries official pathofexile.com/api/trade2 for live Unique/Rare pricing and pre-filtered URLs."""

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
        self._skill_by_name: dict[str, str] = {}
        self._stats_loaded = False
        self._trade_leagues: list[str] = []
        self._leagues_loaded = False
        self._last_request_at = 0.0
        self._rate_limited_until = 0.0
        self._quote_cache: dict[tuple[str, str], tuple[float, TradeListingQuote]] = {}

    def _ensure_stats_loaded(self) -> None:
        if self._stats_loaded:
            return
        self._stats_loaded = True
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

    def _ingest_stats_payload(self, data: dict) -> None:
        """Index /api/trade2/data/stats entries by (group, pattern), flat pattern, and skill name."""
        priority = {
            "skill": 0,
            "explicit": 1,
            "implicit": 2,
            "fractured": 3,
            "desecrated": 4,
            "enchant": 5,
            "rune": 6,
            "pseudo": 7,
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
        # Partial match (e.g. if league name shortened)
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

    def _build_unique_candidates(
        self,
        item: ParsedClipboardItem,
        status_option: str = "securable",
    ) -> list[tuple[dict, list[str]]]:
        """Return progressively relaxed Trade2 queries for a Unique item.

        Order preserves high-value features (Granted Skill Level, extra Rune Sockets,
        Corrupted Implicits) so a Level 20 Frostflame Blueflame Bracers NEVER collapses
        to generic 1 ex listings while Level 20 listings exist!
        """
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

        skill_filters: list[dict] = []
        skill_labels: list[str] = []
        for sk_name, sk_lvl in item.granted_skills:
            sid = self._lookup_skill_stat_id(sk_name)
            if not sid:
                continue
            filt: dict = {"id": sid, "disabled": False}
            if sk_lvl > 0:
                filt["value"] = {"min": sk_lvl}
                skill_labels.append(f"Lv{sk_lvl}+ {sk_name}")
            else:
                skill_labels.append(sk_name)
            skill_filters.append(filt)

        extra_sockets = _is_extra_rune_sockets(item)
        socket_label = f"{item.sockets} Sockets" if extra_sockets else ""

        corrupted_imp_filters: list[dict] = []
        corrupted_imp_labels: list[str] = []
        if item.corrupted and item.implicit_mods:
            for mod in item.implicit_mods:
                sid = self._lookup_stat_id(mod, preferred_group="implicit")
                if not sid:
                    continue
                val = _extract_mod_numeric_value(mod)
                filt = {"id": sid, "disabled": False}
                if val is not None and val >= 1.0:
                    min_v = int(val) if val <= 3 else max(1, int(round(val * 0.85)))
                    filt["value"] = {"min": min_v}
                corrupted_imp_filters.append(filt)
                corrupted_imp_labels.append(_short_mod_label(mod))
                if len(corrupted_imp_filters) >= 2:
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
            sfilters: list[dict] = []
            if use_skills and skill_filters:
                sfilters.extend(copy.deepcopy(skill_filters))
                labels.extend(skill_labels)
            if use_sockets and extra_sockets:
                q["filters"].setdefault("equipment_filters", {"filters": {}})["filters"]["rune_sockets"] = {
                    "min": item.sockets
                }
                labels.append(socket_label)
            if use_corrupted_implicits and corrupted_imp_filters:
                sfilters.extend(copy.deepcopy(corrupted_imp_filters))
                labels.extend(corrupted_imp_labels)
            if corrupted_opt is not None:
                q["filters"].setdefault("misc_filters", {"filters": {}})["filters"]["corrupted"] = {
                    "option": corrupted_opt
                }
                if corrupted_opt == "true":
                    labels.append("Corrupted")
            q["stats"][0]["filters"] = sfilters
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
            # Tier 1: Exact valuable features (Skill + Extra Sockets + Corrupted Implicit + Corrupted)
            if skill_filters or extra_sockets or corrupted_imp_filters:
                _add(_make_payload(True, True, True, "true"))
            # Tier 2: Core value features (Skill + Extra Sockets, drop specific implicit/corrupted lock)
            if skill_filters and extra_sockets:
                _add(_make_payload(True, True, False, None))
            # Tier 3: Granted Skill alone (critical for Lv19/20 skill Uniques!)
            if skill_filters:
                _add(_make_payload(True, False, False, None))
            elif extra_sockets:
                _add(_make_payload(False, True, False, None))
            # Tier 4: Corrupted unique fallback
            _add(_make_payload(False, False, False, "true"))
            # Tier 5: Base unique fallback
            _add(_make_payload(False, False, False, None, extra_note="Sin filtro exacto (base)"))
        else:
            # Uncorrupted Unique
            if skill_filters or extra_sockets:
                _add(_make_payload(True, True, False, "false"))
                if skill_filters:
                    _add(_make_payload(True, False, False, None))
            _add(_make_payload(False, False, False, "false"))
            _add(_make_payload(False, False, False, None))

        return candidates

    def _build_rare_candidates(
        self,
        item: ParsedClipboardItem,
        status_option: str = "securable",
    ) -> list[tuple[dict, list[str]]]:
        """Return progressively relaxed Trade2 queries for a Rare item, prioritizing high-value mods."""
        cat_id = _ITEM_CLASS_TO_CATEGORY.get(item.item_class.strip().lower(), "")

        # Score and rank matched mods by PoE 2 value importance
        scored_mods: list[tuple[float, str, str, Optional[float]]] = []
        mod_pool: list[tuple[str, str]] = (
            [(m, "fractured") for m in item.fractured_mods]
            + [(m, "explicit") for m in item.explicit_mods]
            + [(m, "implicit") for m in item.implicit_mods]
        )
        used_sids: set[str] = set()
        for mod, grp in mod_pool:
            sid = self._lookup_stat_id(mod, preferred_group=grp)
            if not sid or sid in used_sids:
                continue
            used_sids.add(sid)
            weight = 1.0
            for rx, w in _RARE_MOD_PRIORITY:
                if rx.search(mod):
                    weight = max(weight, w)
            val = _extract_mod_numeric_value(mod)
            scored_mods.append((weight, sid, mod, val))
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

            stat_filters: list[dict] = []
            for _w, sid, mod, val in scored_mods[:max_mods]:
                filt: dict = {"id": sid, "disabled": False}
                if val is not None and val >= 1.0:
                    min_v = int(val) if val <= 4 else max(1, int(round(val * ratio)))
                    filt["value"] = {"min": min_v}
                stat_filters.append(filt)
                labels.append(_short_mod_label(mod, max_len=20))
            query["stats"][0]["filters"] = stat_filters
            return {"query": query, "sort": {"price": "asc"}}, labels

        cands: list[tuple[dict, list[str]]] = []
        if scored_mods:
            cands.append(_make_rare(4, 0.80, True))
            if len(scored_mods) >= 3:
                cands.append(_make_rare(3, 0.75, True))
            if len(scored_mods) >= 2:
                cands.append(_make_rare(2, 0.70, False))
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

    def build_prefiltered_url(self, item: ParsedClipboardItem, league: str) -> str:
        """Build a browser URL with pre-filled ?q= JSON so 1-click Trade2 opens the exact filters."""
        league_q = urllib.parse.quote(league)
        base = f"{TRADE2_BASE}/trade2/search/poe2/{league_q}"
        try:
            payload = self.build_search_payload(item)
            q_json = json.dumps(payload, separators=(",", ":"))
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

    def search_item_prices(
        self,
        item: ParsedClipboardItem,
        league: str,
        rates: EconomyRates,
    ) -> Optional[TradeListingQuote]:
        """Execute live Trade2 search with smart tier relaxation + buyout preference + price-fixer trim."""
        cache_key = (league, item.raw_text)
        cached = self._quote_cache.get(cache_key)
        if cached is not None and (time.monotonic() - cached[0]) < 45.0:
            return cached[1]

        resolved_league = self._resolve_trade_league(league)
        league_q = urllib.parse.quote(resolved_league)
        fallback_url = self.build_prefiltered_url(item, resolved_league)

        # Build prioritized search queue:
        # 1. Try Instant Buyout ("securable") on strict & core feature tiers
        # 2. Before dropping core features (like Granted Skill), try Online ("available") on the core tier!
        sec_cands = self.build_search_candidates(item, status_option="securable")
        search_plan: list[tuple[dict, list[str], str]] = []
        if sec_cands:
            search_plan.append((sec_cands[0][0], sec_cands[0][1], "securable"))
            if len(sec_cands) >= 2:
                search_plan.append((sec_cands[1][0], sec_cands[1][1], "securable"))
            # Pick the best core tier (keeps Granted Skill if present) for an "available" retry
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

        # Cap at 4 POSTs per hover check so responses stay snappy and rate-limit safe
        for payload, labels, status_opt in search_plan[:4]:
            sdata, err = self._post_search(league_q, payload)
            if err:
                last_error = err
                # Abort immediately on hard errors (403 / 429 / network)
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
            quote = TradeListingQuote(
                total_matches=best_total,
                applied_filters=best_labels,
                status_option=best_status,
                search_url=search_url,
                query_id=best_qid,
                error_reason=last_error or ("sin ofertas" if not last_error else ""),
            )
            return quote

        # Fetch top 10 cheapest listings
        top_ids = ",".join(best_result_ids[:10])
        try:
            fr = self.session.get(
                f"{TRADE2_BASE}/api/trade2/fetch/{top_ids}",
                params={"query": best_qid, "realm": "poe2"},
                timeout=self.timeout,
            )
            if fr.status_code != 200:
                return TradeListingQuote(
                    total_matches=best_total,
                    applied_filters=best_labels,
                    status_option=best_status,
                    search_url=search_url,
                    query_id=best_qid,
                    error_reason=f"fetch HTTP {fr.status_code}",
                )
            fdata = fr.json()
        except Exception as exc:
            logger.debug("Trade2 fetch failed: %s", exc)
            return TradeListingQuote(
                total_matches=best_total,
                applied_filters=best_labels,
                status_option=best_status,
                search_url=search_url,
                query_id=best_qid,
                error_reason="error al leer ofertas",
            )

        ex_values: list[float] = []
        samples: list[str] = []
        seen_accounts: set[str] = set()
        for row in fdata.get("result", []):
            if not isinstance(row, dict):
                continue
            listing = row.get("listing") or {}
            acct = str(((listing.get("account") or {}).get("name")) or "").lower()
            if acct and acct in seen_accounts:
                continue
            price = listing.get("price") or {}
            amount = price.get("amount")
            currency = str(price.get("currency", "")).lower()
            if not amount or float(amount) <= 0:
                continue
            amt = float(amount)
            ex_v = self._to_exalted(amt, currency, rates)
            if ex_v is not None and ex_v > 0:
                if acct:
                    seen_accounts.add(acct)
                ex_values.append(ex_v)
                if len(samples) < 4:
                    short_c = {"divine": "d", "exalted": "ex", "chaos": "c", "mirror": "mir"}.get(
                        currency, currency
                    )
                    samples.append(f"{amt:g}{short_c}")

        if not ex_values:
            return TradeListingQuote(
                total_matches=best_total,
                applied_filters=best_labels,
                status_option=best_status,
                search_url=search_url,
                query_id=best_qid,
            )

        # Trim extreme bottom outliers (price fixers) and take robust market estimate
        clean = sorted(ex_values)
        if len(clean) >= 6:
            trimmed = clean[2:7]
        elif len(clean) >= 4:
            trimmed = clean[1:]
        else:
            trimmed = clean

        quote = TradeListingQuote(
            total_matches=best_total,
            median_exalted=float(statistics.median(trimmed)),
            min_exalted=float(trimmed[0]),
            max_exalted=float(trimmed[-1]),
            sample_prices=samples,
            applied_filters=best_labels,
            status_option=best_status,
            search_url=search_url,
            query_id=best_qid,
        )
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
            return amount * max(1.0, rates.exalted_per_divine) * 1000.0
        return None
