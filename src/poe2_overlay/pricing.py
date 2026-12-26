"""Live PoE 2 pricing client (poe.ninja primary + poe2scout fallback) and icon cache."""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import io
import json
import logging
import re
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

import requests
from PIL import Image

from .config import default_data_dir
from .models import EconomyRates, PriceEntry

logger = logging.getLogger(__name__)

USER_AGENT = "PoE2PriceOverlay/1.0 (desktop overlay; contact: local)"

POE_NINJA_BASE = "https://poe.ninja/poe2/api/economy"
POE2SCOUT_BASE = "https://api.poe2scout.com/poe2"

EXCHANGE_CATEGORIES = [
    "Currency",
    "Ritual",
    "Fragments",
    "Essences",
    "SoulCores",
    "Idols",
    "Runes",
    "Expedition",
    "Delirium",
    "Breach",
    "Abyss",
    "UncutGems",
    "LineageSupportGems",
    "Verisium",
    "Forgemarks",
]

STASH_ITEM_CATEGORIES = [
    "UniqueWeapons",
    "UniqueArmours",
    "UniqueAccessories",
    "UniqueFlasks",
    "UniqueCharms",
    "UniqueJewels",
    "UniqueSanctumRelics",
    "UniqueTablets",
    "PrecursorTablets",
]

_POECDN_B64_RE = re.compile(r"/gen/image/([A-Za-z0-9+=_-]+)/")


def parse_grid_dims_from_icon_url(icon_url: str, category: str = "") -> tuple[int, int]:
    """Extract (grid_w, grid_h) from a PoE CDN icon URL when embedded in base64 metadata."""
    if icon_url:
        m = _POECDN_B64_RE.search(icon_url)
        if m:
            raw = m.group(1)
            # Pad base64
            pad = "=" * ((4 - len(raw) % 4) % 4)
            try:
                decoded = base64.urlsafe_b64decode(raw + pad).decode("utf-8", errors="ignore")
                data = json.loads(decoded)
                if isinstance(data, list) and len(data) >= 3 and isinstance(data[2], dict):
                    meta = data[2]
                    w = int(meta.get("w", 1))
                    h = int(meta.get("h", 1))
                    if 1 <= w <= 2 and 1 <= h <= 4:
                        return (w, h)
            except Exception:
                pass
    # Fallback heuristics by category
    cat = category.lower()
    if "belt" in cat:
        return (2, 1)
    if "flask" in cat or "charm" in cat:
        return (1, 2)
    return (1, 1)


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def icon_cache_path(icon_url: str, icon_dir: Path) -> Path:
    digest = hashlib.sha1(icon_url.encode("utf-8")).hexdigest()[:16]
    return icon_dir / f"{digest}.png"


class PriceCatalog:
    """In-memory index of priced PoE 2 items with fast name & icon lookups."""

    def __init__(
        self,
        league: str,
        rates: EconomyRates,
        entries: list[PriceEntry],
        icon_dir: Path,
    ) -> None:
        self.league = league
        self.rates = rates
        self.entries = entries
        self.icon_dir = icon_dir
        self._by_name: dict[str, list[PriceEntry]] = {}
        self._by_base: dict[str, list[PriceEntry]] = {}
        self._rebuild_indices()

    def _rebuild_indices(self) -> None:
        self._by_name.clear()
        self._by_base.clear()
        for entry in self.entries:
            key = entry.name.strip().lower()
            self._by_name.setdefault(key, []).append(entry)
            if entry.base_type:
                bkey = entry.base_type.strip().lower()
                self._by_base.setdefault(bkey, []).append(entry)

    def lookup_by_name(
        self,
        name: str,
        base_type: str = "",
        corrupted: Optional[bool] = None,
    ) -> Optional[PriceEntry]:
        """Find best matching price entry for a copied item name."""
        candidates = self._by_name.get(name.strip().lower(), [])
        if not candidates and base_type:
            candidates = self._by_name.get(base_type.strip().lower(), [])
        if not candidates:
            # Partial / normalized fallback
            norm = re.sub(r"\s+", " ", name.strip().lower())
            for k, v in self._by_name.items():
                if norm == k or (len(norm) >= 5 and norm in k):
                    candidates = v
                    break
        if not candidates:
            return None

        filtered = candidates
        if base_type:
            bt_low = base_type.strip().lower()
            bt_matches = [c for c in filtered if c.base_type.lower() == bt_low]
            if bt_matches:
                filtered = bt_matches
        if corrupted is not None:
            c_matches = [c for c in filtered if c.corrupted == corrupted]
            if c_matches:
                filtered = c_matches
        else:
            # Prefer non-corrupted baseline
            nc = [c for c in filtered if not c.corrupted]
            if nc:
                filtered = nc

        # Prefer highest listing count / volume, then median-ish stable entry
        filtered.sort(key=lambda e: (e.listing_count, e.volume_primary, e.exalted_value), reverse=True)
        return filtered[0]

    def visual_candidates(self, min_exalted: float = 0.0) -> list[PriceEntry]:
        """Deduplicated non-corrupted entries with icons suitable for CV matching.

        For items that share an exact icon_url (e.g. Exalted Orb vs Perfect Exalted Orb),
        prefers the common base currency rather than the ultra-rare Perfect/Greater tier,
        and excludes UncutGems (where Lv 1..20 all share one icon and require Ctrl+C/F8).
        """
        by_icon: dict[str, list[PriceEntry]] = {}
        for entry in self.entries:
            if not entry.icon_url:
                continue
            if entry.corrupted:
                continue
            if entry.category == "UncutGems":
                continue
            by_icon.setdefault(entry.icon_url, []).append(entry)

        result: list[PriceEntry] = []
        for url, group in by_icon.items():
            if len(group) > 1:
                def _rep_rank(e: PriceEntry) -> tuple[int, int, float, float]:
                    low_name = e.name.strip().lower()
                    is_rare_tier = 1 if low_name.startswith(("perfect ", "greater ")) else 0
                    # Prefer non-Perfect/Greater base item, then higher listing/volume, then conservative lower price
                    return (
                        1 - is_rare_tier,
                        e.listing_count,
                        e.volume_primary,
                        -e.exalted_value if e.category == "Currency" else e.exalted_value,
                    )
                group.sort(key=_rep_rank, reverse=True)
            best = group[0]
            if best.exalted_value >= min_exalted:
                result.append(best)
        return result


class PricingClient:
    """Fetches PoE 2 economy prices from poe.ninja (primary) with poe2scout fallback."""

    def __init__(self, data_dir: Path | None = None, timeout: float = 12.0) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.cache_dir = self.data_dir / "cache"
        self.icon_dir = self.cache_dir / "icons"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.icon_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    def fetch_leagues(self) -> list[str]:
        """Fetch active PoE 2 league names (first is current challenge league)."""
        try:
            r = self.session.get(f"{POE_NINJA_BASE}/leagues", timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            leagues = [item["id"] for item in data if isinstance(item, dict) and item.get("id")]
            if leagues:
                return leagues
        except Exception as exc:
            logger.warning("poe.ninja leagues failed, trying poe2scout: %s", exc)

        try:
            r = self.session.get(f"{POE2SCOUT_BASE}/Leagues", timeout=self.timeout)
            r.raise_for_status()
            data = r.json()
            leagues = [item["Value"] for item in data if isinstance(item, dict) and item.get("Value")]
            if leagues:
                return leagues
        except Exception as exc:
            logger.warning("poe2scout leagues failed: %s", exc)

        return ["Conquerors of Wraeclast", "HC Conquerors of Wraeclast", "Standard", "Hardcore"]

    def load_catalog(
        self,
        league: str,
        source: str = "poe.ninja",
        cache_ttl_minutes: int = 30,
        force_refresh: bool = False,
        progress_cb: Optional[Callable[[str], None]] = None,
    ) -> PriceCatalog:
        """Load price catalog from cache or fetch fresh from APIs."""
        cache_file = self.cache_dir / f"prices_{_slugify(league)}_{_slugify(source)}.json"
        def _hydrate_mirror_rate(r: EconomyRates, ents: list[PriceEntry]) -> None:
            for e in ents:
                if e.name.strip().lower() == "mirror of kalandra" and e.divine_value >= 50.0:
                    r.divine_per_mirror = float(e.divine_value)
                    return

        if not force_refresh and cache_file.exists():
            try:
                raw = json.loads(cache_file.read_text(encoding="utf-8"))
                age_min = (time.time() - float(raw.get("fetched_at", 0))) / 60.0
                if age_min < cache_ttl_minutes and raw.get("entries"):
                    r_fields = set(EconomyRates.__dataclass_fields__.keys())
                    rates = EconomyRates(**{k: v for k, v in raw["rates"].items() if k in r_fields})
                    entries = [PriceEntry(**e) for e in raw["entries"]]
                    _hydrate_mirror_rate(rates, entries)
                    if progress_cb:
                        progress_cb(f"Precios cargados de caché ({len(entries)} ítems, {age_min:.0f}m)")
                    return PriceCatalog(league=league, rates=rates, entries=entries, icon_dir=self.icon_dir)
            except Exception as exc:
                logger.warning("Failed reading price cache: %s", exc)

        rates: EconomyRates
        entries: list[PriceEntry]

        if source == "poe2scout":
            try:
                rates, entries = self._fetch_from_poe2scout(league, progress_cb)
            except Exception as exc:
                logger.warning("poe2scout failed (%s), falling back to poe.ninja", exc)
                rates, entries = self._fetch_from_poe_ninja(league, progress_cb)
        else:
            try:
                rates, entries = self._fetch_from_poe_ninja(league, progress_cb)
                if not entries:
                    raise RuntimeError("Empty catalog from poe.ninja")
            except Exception as exc:
                logger.warning("poe.ninja failed (%s), falling back to poe2scout", exc)
                rates, entries = self._fetch_from_poe2scout(league, progress_cb)

        _hydrate_mirror_rate(rates, entries)

        # Save disk cache
        try:
            payload = {
                "league": league,
                "fetched_at": time.time(),
                "rates": rates.__dict__,
                "entries": [e.__dict__ for e in entries],
            }
            cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            logger.warning("Could not write price cache: %s", exc)

        return PriceCatalog(league=league, rates=rates, entries=entries, icon_dir=self.icon_dir)

    def _compute_values(
        self,
        primary_value: float,
        primary_currency: str,
        exalted_per_divine: float,
        chaos_per_divine: float,
    ) -> tuple[float, float, float]:
        """Convert primaryValue into (exalted_value, divine_value, chaos_value)."""
        p = primary_currency.lower()
        if p == "divine":
            div_val = primary_value
            ex_val = primary_value * exalted_per_divine
            ch_val = primary_value * chaos_per_divine
        elif p == "exalted":
            ex_val = primary_value
            div_val = primary_value / max(1e-6, exalted_per_divine)
            ch_val = div_val * chaos_per_divine
        elif p == "chaos":
            ch_val = primary_value
            div_val = primary_value / max(1e-6, chaos_per_divine)
            ex_val = div_val * exalted_per_divine
        else:
            ex_val = primary_value
            div_val = primary_value / max(1e-6, exalted_per_divine)
            ch_val = div_val * chaos_per_divine
        return (ex_val, div_val, ch_val)

    def _fetch_from_poe_ninja(
        self,
        league: str,
        progress_cb: Optional[Callable[[str], None]] = None,
    ) -> tuple[EconomyRates, list[PriceEntry]]:
        entries: list[PriceEntry] = []
        ex_per_div = 300.0
        ch_per_div = 25.0

        def _get_exchange(cat: str) -> tuple[str, Optional[dict]]:
            url = f"{POE_NINJA_BASE}/exchange/current/overview"
            try:
                r = self.session.get(url, params={"league": league, "type": cat}, timeout=self.timeout)
                if r.status_code == 200:
                    return cat, r.json()
            except Exception as exc:
                logger.debug("poe.ninja exchange %s failed: %s", cat, exc)
            return cat, None

        def _get_stash(cat: str) -> tuple[str, Optional[dict]]:
            url = f"{POE_NINJA_BASE}/stash/current/item/overview"
            try:
                r = self.session.get(url, params={"league": league, "type": cat}, timeout=self.timeout)
                if r.status_code == 200:
                    return cat, r.json()
            except Exception as exc:
                logger.debug("poe.ninja stash %s failed: %s", cat, exc)
            return cat, None

        if progress_cb:
            progress_cb(f"Descargando economía de poe.ninja ({league})...")

        # Fetch Currency first to establish canonical rates
        _, curr_data = _get_exchange("Currency")
        if curr_data:
            core = curr_data.get("core", {})
            rates_map = core.get("rates", {})
            primary = str(core.get("primary", "divine")).lower()
            if primary == "divine":
                ex_per_div = float(rates_map.get("exalted", ex_per_div))
                ch_per_div = float(rates_map.get("chaos", ch_per_div))
            elif primary == "exalted" and rates_map.get("divine"):
                ex_per_div = 1.0 / max(1e-6, float(rates_map["divine"]))
                if rates_map.get("chaos"):
                    ch_per_div = ex_per_div * float(rates_map["chaos"])

        exchange_results: list[tuple[str, Optional[dict]]] = []
        if curr_data:
            exchange_results.append(("Currency", curr_data))

        other_exchange = [c for c in EXCHANGE_CATEGORIES if c != "Currency"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs_ex = [pool.submit(_get_exchange, c) for c in other_exchange]
            futs_st = [pool.submit(_get_stash, c) for c in STASH_ITEM_CATEGORIES]
            for f in concurrent.futures.as_completed(futs_ex):
                exchange_results.append(f.result())
            stash_results = [f.result() for f in concurrent.futures.as_completed(futs_st)]

        # Parse Exchange results
        seen_ids: set[str] = set()
        for cat, data in exchange_results:
            if not data:
                continue
            core = data.get("core", {})
            primary = str(core.get("primary", "divine")).lower()
            rates_map = core.get("rates", {})
            local_ex_per_div = float(rates_map.get("exalted", ex_per_div)) if primary == "divine" else ex_per_div
            local_ch_per_div = float(rates_map.get("chaos", ch_per_div)) if primary == "divine" else ch_per_div

            items_by_id: dict[str, dict] = {}
            for item_meta in core.get("items", []):
                if item_meta.get("id"):
                    items_by_id[item_meta["id"]] = item_meta
            for item_meta in data.get("items", []):
                if item_meta.get("id"):
                    items_by_id[item_meta["id"]] = item_meta

            # Ensure primary currency itself (e.g. Divine Orb) is indexed!
            if primary in items_by_id and f"ex:{primary}" not in seen_ids:
                meta = items_by_id[primary]
                ex_v, div_v, ch_v = self._compute_values(1.0, primary, local_ex_per_div, local_ch_per_div)
                img_url = str(meta.get("image", ""))
                gw, gh = parse_grid_dims_from_icon_url(img_url, cat)
                entries.append(
                    PriceEntry(
                        item_id=primary,
                        name=str(meta.get("name", primary.title())),
                        category=str(meta.get("category", cat)),
                        exalted_value=ex_v,
                        divine_value=div_v,
                        chaos_value=ch_v,
                        icon_url=img_url,
                        grid_w=gw,
                        grid_h=gh,
                        volume_primary=99999.0,
                        source="poe.ninja",
                    )
                )
                seen_ids.add(f"ex:{primary}")

            for line in data.get("lines", []):
                lid = str(line.get("id", ""))
                if not lid or f"ex:{lid}" in seen_ids:
                    continue
                meta = items_by_id.get(lid, {})
                name = str(meta.get("name") or lid)
                pv = float(line.get("primaryValue", 0.0) or 0.0)
                if pv <= 0:
                    continue
                ex_v, div_v, ch_v = self._compute_values(pv, primary, local_ex_per_div, local_ch_per_div)
                img_url = str(meta.get("image", ""))
                gw, gh = parse_grid_dims_from_icon_url(img_url, cat)
                entries.append(
                    PriceEntry(
                        item_id=lid,
                        name=name,
                        category=cat,
                        exalted_value=ex_v,
                        divine_value=div_v,
                        chaos_value=ch_v,
                        icon_url=img_url,
                        grid_w=gw,
                        grid_h=gh,
                        volume_primary=float(line.get("volumePrimaryValue", 0.0) or 0.0),
                        source="poe.ninja",
                    )
                )
                seen_ids.add(f"ex:{lid}")

        # Parse Stash Item results (Uniques, Tablets)
        for cat, data in stash_results:
            if not data:
                continue
            core = data.get("core", {})
            primary = str(core.get("primary", "divine")).lower()
            rates_map = core.get("rates", {})
            local_ex_per_div = float(rates_map.get("exalted", ex_per_div)) if primary == "divine" else ex_per_div
            local_ch_per_div = float(rates_map.get("chaos", ch_per_div)) if primary == "divine" else ch_per_div

            for line in data.get("lines", []):
                name = str(line.get("name", "")).strip()
                pv = float(line.get("primaryValue", 0.0) or 0.0)
                if not name or pv <= 0:
                    continue
                ex_v, div_v, ch_v = self._compute_values(pv, primary, local_ex_per_div, local_ch_per_div)
                img_url = str(line.get("icon", ""))
                gw, gh = parse_grid_dims_from_icon_url(img_url, str(line.get("category", cat)))
                entries.append(
                    PriceEntry(
                        item_id=str(line.get("itemId") or line.get("detailsId") or name),
                        name=name,
                        base_type=str(line.get("baseType", "")),
                        category=cat,
                        exalted_value=ex_v,
                        divine_value=div_v,
                        chaos_value=ch_v,
                        icon_url=img_url,
                        grid_w=gw,
                        grid_h=gh,
                        listing_count=int(line.get("listingCount", 0) or 0),
                        corrupted=bool(line.get("corrupted", False)),
                        variant=str(line.get("variant", "") or ""),
                        source="poe.ninja",
                    )
                )

        rates = EconomyRates(
            league=league,
            exalted_per_divine=ex_per_div,
            chaos_per_divine=ch_per_div,
            source="poe.ninja",
            fetched_at=time.time(),
        )
        if progress_cb:
            progress_cb(f"poe.ninja listo: {len(entries)} ítems (1 Div = {ex_per_div:.0f} Ex)")
        return rates, entries

    def _fetch_from_poe2scout(
        self,
        league: str,
        progress_cb: Optional[Callable[[str], None]] = None,
    ) -> tuple[EconomyRates, list[PriceEntry]]:
        if progress_cb:
            progress_cb(f"Descargando economía de poe2scout ({league})...")

        ex_per_div = 300.0
        ch_per_div = 25.0
        try:
            lr = self.session.get(f"{POE2SCOUT_BASE}/Leagues", timeout=self.timeout)
            lr.raise_for_status()
            for row in lr.json():
                if str(row.get("Value", "")).lower() == league.lower():
                    if row.get("DivinePrice"):
                        ex_per_div = float(row["DivinePrice"])
                    if row.get("ChaosDivinePrice"):
                        ch_per_div = float(row["ChaosDivinePrice"])
                    break
        except Exception as exc:
            logger.debug("poe2scout league lookup error: %s", exc)

        lname = urllib.parse.quote(league)
        cats_r = self.session.get(f"{POE2SCOUT_BASE}/Leagues/{lname}/Items/Categories", timeout=self.timeout)
        cats_r.raise_for_status()
        cats_data = cats_r.json()

        curr_cats = [c["ApiId"] for c in cats_data.get("CurrencyCategories", []) if c.get("ApiId")]
        uniq_cats = [c["ApiId"] for c in cats_data.get("UniqueCategories", []) if c.get("ApiId")]

        entries: list[PriceEntry] = []

        def _fetch_pages(kind: str, cat_id: str) -> list[PriceEntry]:
            out: list[PriceEntry] = []
            page = 1
            while page <= 15:
                endpoint = (
                    f"{POE2SCOUT_BASE}/Leagues/{lname}/Currencies/ByCategory"
                    if kind == "currency"
                    else f"{POE2SCOUT_BASE}/Leagues/{lname}/Uniques/ByCategory"
                )
                r = self.session.get(
                    endpoint,
                    params={"category": cat_id, "page": page, "perPage": 100, "referenceCurrency": "exalted"},
                    timeout=self.timeout,
                )
                if r.status_code != 200:
                    break
                data = r.json()
                items = data.get("Items", [])
                if not items:
                    break
                for it in items:
                    price = it.get("CurrentPrice")
                    if price is None or float(price) <= 0:
                        continue
                    ex_v = float(price)
                    div_v = ex_v / max(1e-6, ex_per_div)
                    ch_v = div_v * ch_per_div
                    meta = it.get("ItemMetadata") or {}
                    name = str(it.get("Name") or it.get("Text") or meta.get("name") or "")
                    base_type = str(meta.get("base_type") or it.get("Type") or "")
                    icon_url = str(meta.get("icon") or it.get("IconUrl") or "").replace("//gen/image", "/gen/image")
                    gw, gh = parse_grid_dims_from_icon_url(icon_url, cat_id)
                    out.append(
                        PriceEntry(
                            item_id=str(it.get("ApiId") or it.get("ItemId") or name),
                            name=name,
                            base_type=base_type,
                            category=cat_id,
                            exalted_value=ex_v,
                            divine_value=div_v,
                            chaos_value=ch_v,
                            icon_url=icon_url,
                            grid_w=gw,
                            grid_h=gh,
                            listing_count=int(it.get("CurrentQuantity") or 0),
                            source="poe2scout",
                        )
                    )
                if page >= int(data.get("Pages", 1) or 1):
                    break
                page += 1
            return out

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_fetch_pages, "currency", c) for c in curr_cats]
            futs += [pool.submit(_fetch_pages, "unique", c) for c in uniq_cats]
            for f in concurrent.futures.as_completed(futs):
                try:
                    entries.extend(f.result())
                except Exception as exc:
                    logger.debug("poe2scout category failed: %s", exc)

        rates = EconomyRates(
            league=league,
            exalted_per_divine=ex_per_div,
            chaos_per_divine=ch_per_div,
            source="poe2scout",
            fetched_at=time.time(),
        )
        if progress_cb:
            progress_cb(f"poe2scout listo: {len(entries)} ítems (1 Div = {ex_per_div:.0f} Ex)")
        return rates, entries

    def ensure_icons(
        self,
        catalog: PriceCatalog,
        min_exalted: float = 0.2,
        max_workers: int = 12,
        progress_cb: Optional[Callable[[str], None]] = None,
    ) -> int:
        """Download and normalize (to RGBA PNG) any uncached icons for visual matching."""
        candidates = catalog.visual_candidates(min_exalted=min_exalted)
        missing: list[str] = []
        seen: set[str] = set()
        for entry in candidates:
            if not entry.icon_url or entry.icon_url in seen:
                continue
            seen.add(entry.icon_url)
            if not icon_cache_path(entry.icon_url, self.icon_dir).exists():
                missing.append(entry.icon_url)

        if not missing:
            return 0

        if progress_cb:
            progress_cb(f"Descargando {len(missing)} íconos de PoE 2 (solo la primera vez)...")

        downloaded = 0

        def _dl(url: str) -> bool:
            target = icon_cache_path(url, self.icon_dir)
            try:
                r = self.session.get(url, timeout=self.timeout)
                if r.status_code != 200:
                    return False
                im = Image.open(io.BytesIO(r.content)).convert("RGBA")
                im.save(target, format="PNG")
                return True
            except Exception:
                return False

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            for ok in pool.map(_dl, missing):
                if ok:
                    downloaded += 1

        if progress_cb:
            progress_cb(f"Íconos listos ({downloaded} nuevos descargados)")
        return downloaded
