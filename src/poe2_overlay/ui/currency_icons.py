"""Official PoE 2 currency orb QPixmap cache (Divine, Exalted, Chaos, Mirror of Kalandra, etc.)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QRadialGradient

from ..pricing import PriceCatalog, icon_cache_path

# Canonical currency key -> PoE 2 catalog item name
_CURRENCY_ITEM_NAMES: dict[str, str] = {
    "divine": "Divine Orb",
    "exalted": "Exalted Orb",
    "chaos": "Chaos Orb",
    "mirror": "Mirror of Kalandra",
    "vaal": "Vaal Orb",
    "regal": "Regal Orb",
    "alch": "Orb of Alchemy",
    "annul": "Orb of Annulment",
    "chance": "Orb of Chance",
    "gcp": "Gemcutter's Prism",
    "artificer": "Artificer's Orb",
}

_CURRENCY_ALIASES: dict[str, str] = {
    "div": "divine",
    "divine": "divine",
    "d": "divine",
    "ex": "exalted",
    "exalted": "exalted",
    "c": "chaos",
    "chaos": "chaos",
    "mir": "mirror",
    "mirror": "mirror",
    "kalandra": "mirror",
    "vaal": "vaal",
    "regal": "regal",
    "alch": "alch",
    "alchemy": "alch",
    "annul": "annul",
    "annulment": "annul",
    "chance": "chance",
    "gcp": "gcp",
    "artificer": "artificer",
}

# Fallback procedural orb colors: (center_hex, edge_hex, border_hex, letter)
_FALLBACK_STYLE: dict[str, tuple[str, str, str, str]] = {
    "mirror": ("#E0F2FE", "#6366F1", "#C084FC", "M"),
    "divine": ("#FEF08A", "#B45309", "#FBBF24", "D"),
    "exalted": ("#FDE68A", "#92400E", "#D97706", "E"),
    "chaos": ("#FCD34D", "#78350F", "#B45309", "C"),
    "vaal": ("#FCA5A5", "#7F1D1D", "#EF4444", "V"),
    "regal": ("#93C5FD", "#1E3A8A", "#60A5FA", "R"),
    "alch": ("#FDE68A", "#854D0E", "#EAB308", "A"),
    "annul": ("#E2E8F0", "#334155", "#94A3B8", "N"),
    "chance": ("#FDBA74", "#7C2D12", "#FB923C", "?"),
}


def normalize_currency_key(raw: str) -> str:
    return _CURRENCY_ALIASES.get(raw.strip().lower(), raw.strip().lower())


def currency_display_color(currency_key: str) -> str:
    key = normalize_currency_key(currency_key)
    return {
        "mirror": "#E9D5FF",
        "divine": "#FEF08A",
        "exalted": "#FCD34D",
        "chaos": "#FDBA74",
        "vaal": "#FCA5A5",
        "annul": "#E2E8F0",
    }.get(key, "#E2E8F0")


class CurrencyIconCache:
    """Loads cached official PoE 2 currency PNGs into smooth QPixmaps with procedural orb fallbacks."""

    def __init__(self) -> None:
        self._paths: dict[str, Path] = {}
        self._base_pixmaps: dict[str, QPixmap] = {}
        self._scaled_cache: dict[tuple[str, int], QPixmap] = {}

    def load_from_catalog(self, catalog: PriceCatalog) -> None:
        """Index downloaded official currency icons from the loaded PriceCatalog."""
        self._paths.clear()
        self._base_pixmaps.clear()
        self._scaled_cache.clear()

        name_to_key = {item_name.lower(): key for key, item_name in _CURRENCY_ITEM_NAMES.items()}
        for entry in catalog.entries:
            key = name_to_key.get(entry.name.strip().lower())
            if not key or not entry.icon_url:
                continue
            p = icon_cache_path(entry.icon_url, catalog.icon_dir)
            if p.exists():
                self._paths[key] = p

    def get_pixmap(self, currency_key: str, size: int = 16) -> QPixmap:
        key = normalize_currency_key(currency_key)
        cache_k = (key, size)
        cached = self._scaled_cache.get(cache_k)
        if cached is not None:
            return cached

        base = self._base_pixmaps.get(key)
        if base is None:
            p = self._paths.get(key)
            if p is not None and p.exists():
                loaded = QPixmap(str(p))
                if not loaded.isNull():
                    base = loaded
                    self._base_pixmaps[key] = base

        if base is not None and not base.isNull():
            scaled = base.scaled(
                size,
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._scaled_cache[cache_k] = scaled
            return scaled

        fallback = self._make_fallback_orb(key, size)
        self._scaled_cache[cache_k] = fallback
        return fallback

    @staticmethod
    def _make_fallback_orb(key: str, size: int) -> QPixmap:
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        c1, c2, border, letter = _FALLBACK_STYLE.get(key, ("#CBD5E1", "#334155", "#94A3B8", "¤"))
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        grad = QRadialGradient(size * 0.35, size * 0.35, size * 0.65)
        grad.setColorAt(0.0, QColor(c1))
        grad.setColorAt(1.0, QColor(c2))
        p.setBrush(grad)
        p.setPen(QPen(QColor(border), 1.2))
        p.drawEllipse(1, 1, size - 2, size - 2)
        font = QFont("Segoe UI", max(6, int(size * 0.48)), QFont.Weight.ExtraBold)
        p.setFont(font)
        p.setPen(QColor("#0B0F19"))
        p.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, letter)
        p.end()
        return pix
