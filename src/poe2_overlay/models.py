"""Core data models for PoE 2 Price Overlay v2."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class PriceEntry:
    """Single item price record normalized to Exalted and Divine Orbs."""

    item_id: str
    name: str
    category: str
    exalted_value: float
    divine_value: float
    chaos_value: float = 0.0
    base_type: str = ""
    icon_url: str = ""
    grid_w: int = 1
    grid_h: int = 1
    listing_count: int = 0
    volume_primary: float = 0.0
    corrupted: bool = False
    variant: str = ""
    source: str = "poe.ninja"

    @property
    def is_stackable(self) -> bool:
        """True if item displays a corner stack count or tablet charge count to mask out."""
        return self.category in {
            "Currency",
            "Fragments",
            "Abyss",
            "Essences",
            "SoulCores",
            "Runes",
            "Ritual",
            "Expedition",
            "Delirium",
            "Breach",
            "Verisium",
            "Forgemarks",
            "UncutGems",
            "PrecursorTablets",
            "UniqueTablets",
        }

    @property
    def is_multipliable_stack(self) -> bool:
        """True if top-left stack count multiplies total price (excludes Tablets whose corner number is uses)."""
        return self.category in {
            "Currency",
            "Fragments",
            "Abyss",
            "Essences",
            "SoulCores",
            "Runes",
            "Ritual",
            "Expedition",
            "Delirium",
            "Breach",
            "Verisium",
            "Forgemarks",
        }


@dataclass
class EconomyRates:
    """Reference currency exchange rates for a league."""

    league: str
    exalted_per_divine: float = 300.0
    chaos_per_divine: float = 25.0
    divine_per_mirror: float = 1500.0
    source: str = "poe.ninja"
    fetched_at: float = 0.0


@dataclass
class ScanZone:
    """A calibrated rectangular grid zone on screen (in screen pixels)."""

    name: str
    x: int
    y: int
    width: int
    height: int
    cols: int = 12
    rows: int = 10
    enabled: bool = True
    zone_type: str = "generic"  # "ritual" | "inventory" | "stash" | "stash_quad" | "generic"

    @property
    def cell_width(self) -> float:
        return self.width / max(1, self.cols)

    @property
    def cell_height(self) -> float:
        return self.height / max(1, self.rows)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "x": int(self.x),
            "y": int(self.y),
            "width": int(self.width),
            "height": int(self.height),
            "cols": int(self.cols),
            "rows": int(self.rows),
            "enabled": bool(self.enabled),
            "zone_type": str(self.zone_type),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ScanZone":
        name = str(data.get("name", "Zone"))
        ztype = str(data.get("zone_type", ""))
        if not ztype:
            low = name.lower()
            if "ritual" in low:
                ztype = "ritual"
            elif "inv" in low:
                ztype = "inventory"
            elif "quad" in low:
                ztype = "stash_quad"
            elif "stash" in low:
                ztype = "stash"
            else:
                ztype = "generic"
        return cls(
            name=name,
            x=int(data.get("x", 0)),
            y=int(data.get("y", 0)),
            width=int(data.get("width", 500)),
            height=int(data.get("height", 500)),
            cols=int(data.get("cols", 12)),
            rows=int(data.get("rows", 10)),
            enabled=bool(data.get("enabled", True)),
            zone_type=ztype,
        )


@dataclass
class DetectedItem:
    """An item matched visually inside a grid zone."""

    zone_name: str
    col: int
    row: int
    grid_w: int
    grid_h: int
    screen_x: int
    screen_y: int
    screen_w: int
    screen_h: int
    entry: PriceEntry
    confidence: float
    stack_size: int = 1
    dimmed: bool = False
    is_best_pick: bool = False
    tribute_cost: Optional[int] = None

    @property
    def total_exalted(self) -> float:
        return self.entry.exalted_value * max(1, self.stack_size)

    @property
    def total_divine(self) -> float:
        return self.entry.divine_value * max(1, self.stack_size)

    @property
    def exalted_per_1k_tribute(self) -> Optional[float]:
        if self.tribute_cost and self.tribute_cost > 0:
            return (self.total_exalted / self.tribute_cost) * 1000.0
        return None


@dataclass
class ParsedClipboardItem:
    """Parsed structure of a PoE 2 item copied with Ctrl+C (English or Spanish client)."""

    raw_text: str
    item_class: str = ""
    rarity: str = "Normal"
    name: str = ""
    base_type: str = ""
    item_level: int = 0
    quality: int = 0
    stack_size: int = 1
    corrupted: bool = False
    unidentified: bool = False
    sockets: int = 0
    tribute_cost: Optional[int] = None
    locale: str = "en"  # "en" | "es"
    granted_skills: list[tuple[str, int]] = field(default_factory=list)  # [(skill_name, trade_level)]
    implicit_mods: list[str] = field(default_factory=list)
    explicit_mods: list[str] = field(default_factory=list)
    enchant_mods: list[str] = field(default_factory=list)
    rune_mods: list[str] = field(default_factory=list)
    fractured_mods: list[str] = field(default_factory=list)
    desecrated_mods: list[str] = field(default_factory=list)
    properties: dict[str, str] = field(default_factory=dict)

    @property
    def display_name(self) -> str:
        if self.name and self.base_type and self.name != self.base_type:
            return f"{self.name} ({self.base_type})"
        return self.name or self.base_type or "Unknown Item"


@dataclass
class InteractiveStatOption:
    """One selectable stat row in the interactive F8/Ctrl+C price-check popup."""

    mod_text: str
    mod_kind: str  # "skill" | "desecrated" | "fractured" | "implicit" | "rune" | "enchant" | "explicit"
    trade_ids: list[str] = field(default_factory=list)
    rolled_value: Optional[float] = None
    min_value: Optional[float] = None
    checked: bool = False
    priority: float = 0.0


@dataclass
class TradeListingEntry:
    """Single live Trade2 market listing displayed inside the interactive price-check popup."""

    price_amount: float
    price_currency: str
    price_label: str
    exalted_value: float
    account_name: str = ""
    indexed_ago: str = ""
    is_instant_buyout: bool = False
    item_summary: str = ""


@dataclass
class TradeListingQuote:
    """Summary of live official PoE 2 Trade listings for an item."""

    total_matches: int = 0
    median_exalted: Optional[float] = None
    min_exalted: Optional[float] = None
    max_exalted: Optional[float] = None
    sample_prices: list[str] = field(default_factory=list)
    listings: list[TradeListingEntry] = field(default_factory=list)
    applied_filters: list[str] = field(default_factory=list)
    status_option: str = ""
    search_url: str = ""
    query_id: str = ""
    error_reason: str = ""


@dataclass
class ClipboardPriceResult:
    """Result of pricing an individual item via Ctrl+C hotkey."""

    item: ParsedClipboardItem
    screen_x: int
    screen_y: int
    exalted_value: Optional[float] = None
    divine_value: Optional[float] = None
    price_label: str = "Sin precio"
    tier: str = "low"  # divine | high | mid | low
    source: str = ""
    notes: list[str] = field(default_factory=list)
    filter_tags: list[str] = field(default_factory=list)
    base_floor_label: str = ""
    is_loading: bool = False
    trade_url: str = ""
    matched_entry: Optional[PriceEntry] = None
    trade_quote: Optional[TradeListingQuote] = None
    exalted_per_1k_tribute: Optional[float] = None


@dataclass
class SessionScanRecord:
    """One recorded scan snapshot in the session loot tracker."""

    timestamp: float
    zone_name: str
    item_count: int
    total_exalted: float
    total_divine: float
    best_item_name: str = ""
    best_item_exalted: float = 0.0
    items_summary: list[dict] = field(default_factory=list)


def _fmt_clean_number(val: float, round_whole: bool = False) -> str:
    """Format currency amounts crisply (whole integers when round_whole=True for F7 badges)."""
    if round_whole:
        if val >= 10000:
            return f"{val / 1000.0:.0f}k"
        if val >= 1000:
            s = f"{val / 1000.0:.1f}k"
            return s.replace(".0k", "k")
        if val >= 0.5:
            return f"{int(round(val)):,}"
        return "<1"

    if val >= 10000:
        return f"{val / 1000.0:.1f}k".replace(".0k", "k")
    if val >= 100:
        return f"{val:,.0f}"
    if val >= 10:
        s = f"{val:.1f}"
        return s[:-2] if s.endswith(".0") else s
    if val >= 1:
        s = f"{val:.1f}"
        return s[:-2] if s.endswith(".0") else s
    if val >= 0.5:
        return "1"
    return "<1"


def format_price_parts(
    exalted_value: float,
    divine_value: float,
    display_unit: str = "auto",
    divine_per_mirror: float = 0.0,
    round_whole: bool = False,
) -> tuple[str, str, str]:
    """Return (amount_str, currency_key, tier) for icon-based price rendering.

    currency_key is one of: 'mirror' | 'divine' | 'exalted'
    tier is one of: 'mirror' | 'divine' | 'high' | 'mid' | 'low'
    """
    is_mirror = divine_per_mirror >= 50.0 and divine_value >= (divine_per_mirror * 0.85)
    if is_mirror:
        tier = "mirror"
    elif divine_value >= 1.0:
        tier = "divine"
    elif exalted_value >= 50.0:
        tier = "high"
    elif exalted_value >= 10.0:
        tier = "mid"
    else:
        tier = "low"

    if display_unit == "auto" and is_mirror:
        mirror_val = divine_value / divine_per_mirror
        return _fmt_clean_number(mirror_val, round_whole=round_whole), "mirror", tier

    if display_unit == "divine" or (display_unit == "auto" and divine_value >= 0.8):
        return _fmt_clean_number(divine_value, round_whole=round_whole), "divine", tier

    return _fmt_clean_number(exalted_value, round_whole=round_whole), "exalted", tier


def format_price(
    exalted_value: float,
    divine_value: float,
    display_unit: str = "auto",
    divine_per_mirror: float = 0.0,
) -> tuple[str, str]:
    """Return (formatted_label, tier) for an item's price.

    Tiers:
      - 'mirror': >= 0.85 Mirror of Kalandra
      - 'divine': >= 1.0 Divine
      - 'high':   >= 50 Exalted
      - 'mid':    >= 10 Exalted
      - 'low':    < 10 Exalted
    """
    is_mirror = divine_per_mirror >= 50.0 and divine_value >= (divine_per_mirror * 0.85)
    if is_mirror:
        tier = "mirror"
    elif divine_value >= 1.0:
        tier = "divine"
    elif exalted_value >= 50.0:
        tier = "high"
    elif exalted_value >= 10.0:
        tier = "mid"
    else:
        tier = "low"

    if display_unit == "auto" and is_mirror:
        mirror_val = divine_value / divine_per_mirror
        return f"{_fmt_clean_number(mirror_val)} mir", tier

    if display_unit == "divine" or (display_unit == "auto" and divine_value >= 0.8):
        if divine_value >= 100:
            return f"{divine_value:,.0f}d", tier
        if divine_value >= 10:
            return f"{divine_value:.1f}d", tier
        return f"{divine_value:.2f}d", tier

    if exalted_value >= 1000:
        return f"{exalted_value / 1000.0:.1f}k ex", tier
    if exalted_value >= 10:
        return f"{exalted_value:.0f} ex", tier
    if exalted_value >= 0.1:
        return f"{exalted_value:.1f} ex", tier
    return "<0.1 ex", tier
