"""Live official Path of Exile 2 Trade API client for Rare/Unique hover price checks."""

from __future__ import annotations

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
TRADE2_UA = "OAuth poe2-price-overlay/2.0 (contact: local-desktop-overlay)"

_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")


def _normalize_mod_pattern(text: str) -> str:
    """Convert a concrete mod line like '+85 to maximum Life' into '# to maximum life'."""
    cleaned = re.sub(r"\s*\((?:implicit|enchant|rune|fractured|desecrated)\)\s*$", "", text.strip(), flags=re.I)
    cleaned = _NUM_RE.sub("#", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def _extract_mod_numeric_value(text: str) -> Optional[float]:
    nums = [float(x) for x in _NUM_RE.findall(text)]
    if not nums:
        return None
    # For range mods like "Adds 12 to 24 Fire Damage", use the average
    if len(nums) >= 2 and " to " in text.lower():
        return sum(nums[:2]) / 2.0
    return abs(nums[0])


class PoE2TradeClient:
    """Queries official pathofexile.com/api/trade2 for live Rare/Unique pricing and pre-filtered URLs."""

    def __init__(self, data_dir: Path | None = None, timeout: float = 5.0) -> None:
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
            }
        )
        self._stat_map: dict[str, str] = {}
        self._stats_loaded = False
        self._last_request_at = 0.0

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

        # Prioritize explicit, then implicit, then pseudo/enchant
        priority = {"explicit": 0, "implicit": 1, "enchant": 2, "rune": 3}
        groups = sorted(
            data.get("result", []),
            key=lambda g: priority.get(str(g.get("id", "")).lower(), 9),
        )
        for group in groups:
            for entry in group.get("entries", []):
                sid = str(entry.get("id", ""))
                txt = str(entry.get("text", ""))
                if not sid or not txt:
                    continue
                pat = _normalize_mod_pattern(txt)
                if pat not in self._stat_map:
                    self._stat_map[pat] = sid

    def build_search_payload(self, item: ParsedClipboardItem) -> dict:
        """Build a PoE 2 Trade API search payload for a Unique or Rare item."""
        self._ensure_stats_loaded()

        query: dict = {
            "status": {"option": "available"},
            "stats": [{"type": "and", "filters": []}],
        }

        if item.rarity == "Unique" and item.name:
            query["name"] = item.name
            if item.base_type and item.base_type != item.name:
                query["type"] = item.base_type
        elif item.base_type:
            query["type"] = item.base_type

        filters: dict = {}
        if item.corrupted:
            filters.setdefault("misc_filters", {"filters": {}})["filters"]["corrupted"] = {"option": "true"}

        # For Rares, add top matched stat filters at ~80% of rolled value so similar listings appear
        if item.rarity == "Rare" and self._stat_map:
            stat_filters: list[dict] = []
            for mod in item.explicit_mods + item.implicit_mods:
                pat = _normalize_mod_pattern(mod)
                sid = self._stat_map.get(pat)
                if not sid:
                    continue
                val = _extract_mod_numeric_value(mod)
                filt: dict = {"id": sid, "disabled": False}
                if val is not None and val >= 1.0:
                    # 80% lower bound for realistic comparable market listings
                    min_v = int(val) if val <= 4 else max(1, int(round(val * 0.80)))
                    filt["value"] = {"min": min_v}
                stat_filters.append(filt)
                if len(stat_filters) >= 4:
                    break
            query["stats"][0]["filters"] = stat_filters

        if filters:
            query["filters"] = filters

        return {"query": query, "sort": {"price": "asc"}}

    def search_item_prices(
        self,
        item: ParsedClipboardItem,
        league: str,
        rates: EconomyRates,
    ) -> Optional[TradeListingQuote]:
        """Execute a live Trade2 search and return median/min/max Exalted prices + pre-filtered URL."""
        # Respect basic polite spacing between queries
        now = time.monotonic()
        if (now - self._last_request_at) < 0.7:
            return None
        self._last_request_at = now

        payload = self.build_search_payload(item)
        league_q = urllib.parse.quote(league)
        search_endpoint = f"{TRADE2_BASE}/api/trade2/search/poe2/{league_q}"

        try:
            r = self.session.post(search_endpoint, json=payload, timeout=self.timeout)
            if r.status_code != 200:
                logger.debug("Trade2 search returned HTTP %s", r.status_code)
                return None
            sdata = r.json()
        except Exception as exc:
            logger.debug("Trade2 search failed: %s", exc)
            return None

        qid = str(sdata.get("id", ""))
        result_ids = sdata.get("result", [])
        total = int(sdata.get("total", 0) or 0)
        search_url = f"{TRADE2_BASE}/trade2/search/poe2/{league_q}/{qid}" if qid else f"{TRADE2_BASE}/trade2/search/poe2/{league_q}"

        if not qid or not result_ids:
            return TradeListingQuote(total_matches=total, search_url=search_url, query_id=qid)

        # Fetch top 10 cheapest listings
        top_ids = ",".join(str(x) for x in result_ids[:10])
        try:
            fr = self.session.get(
                f"{TRADE2_BASE}/api/trade2/fetch/{top_ids}",
                params={"query": qid, "realm": "poe2"},
                timeout=self.timeout,
            )
            if fr.status_code != 200:
                return TradeListingQuote(total_matches=total, search_url=search_url, query_id=qid)
            fdata = fr.json()
        except Exception as exc:
            logger.debug("Trade2 fetch failed: %s", exc)
            return TradeListingQuote(total_matches=total, search_url=search_url, query_id=qid)

        ex_values: list[float] = []
        samples: list[str] = []
        for row in fdata.get("result", []):
            price = (row.get("listing") or {}).get("price") or {}
            amount = price.get("amount")
            currency = str(price.get("currency", "")).lower()
            if not amount or float(amount) <= 0:
                continue
            amt = float(amount)
            ex_v = self._to_exalted(amt, currency, rates)
            if ex_v is not None and ex_v > 0:
                ex_values.append(ex_v)
                if len(samples) < 4:
                    short_c = {"divine": "d", "exalted": "ex", "chaos": "c"}.get(currency, currency)
                    samples.append(f"{amt:g}{short_c}")

        if not ex_values:
            return TradeListingQuote(total_matches=total, search_url=search_url, query_id=qid)

        # Trim extreme outlier at bottom (price fixers) when >= 4 listings exist
        clean = sorted(ex_values)
        trimmed = clean[1:] if len(clean) >= 4 else clean
        return TradeListingQuote(
            total_matches=total,
            median_exalted=float(statistics.median(trimmed)),
            min_exalted=float(trimmed[0]),
            max_exalted=float(trimmed[-1]),
            sample_prices=samples,
            search_url=search_url,
            query_id=qid,
        )

    @staticmethod
    def _to_exalted(amount: float, currency: str, rates: EconomyRates) -> Optional[float]:
        if currency in {"exalted", "ex"}:
            return amount
        if currency in {"divine", "div"}:
            return amount * max(1.0, rates.exalted_per_divine)
        if currency in {"chaos", "c"}:
            ex_per_ch = rates.exalted_per_divine / max(1.0, rates.chaos_per_divine)
            return amount * ex_per_ch
        return None
