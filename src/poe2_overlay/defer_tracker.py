"""Persistent Ritual Defer / high-value item reminder tracker."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from .config import default_data_dir
from .models import DetectedItem


@dataclass
class DeferredItem:
    """High-value Ritual item seen in an altar and tracked until bought or dismissed."""

    name: str
    category: str
    exalted_value: float
    divine_value: float
    first_seen: float
    last_seen: float
    times_seen: int = 1
    status: str = "pending"  # "pending" | "bought" | "dismissed"
    last_altar_sig: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "DeferredItem":
        return cls(
            name=str(d.get("name", "")),
            category=str(d.get("category", "")),
            exalted_value=float(d.get("exalted_value", 0.0)),
            divine_value=float(d.get("divine_value", 0.0)),
            first_seen=float(d.get("first_seen", time.time())),
            last_seen=float(d.get("last_seen", time.time())),
            times_seen=max(1, int(d.get("times_seen", 1))),
            status=str(d.get("status", "pending")),
            last_altar_sig=str(d.get("last_altar_sig", "")),
        )


class DeferTracker:
    """Tracks high-value Ritual items across altars so players never lose track of deferred drops."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.path = self.data_dir / "deferred_items.json"
        self.items: list[DeferredItem] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self.items = [DeferredItem.from_dict(x) for x in raw if isinstance(x, dict) and x.get("name")]
        except Exception:
            self.items = []

    def save(self) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps([asdict(it) for it in self.items], indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    def pending_items(self) -> list[DeferredItem]:
        """Return currently pending tracked items ordered by value descending."""
        return sorted(
            [it for it in self.items if it.status == "pending"],
            key=lambda it: it.exalted_value,
            reverse=True,
        )

    def observe_ritual_scan(
        self,
        detections: list[DetectedItem],
        min_track_exalted: float = 50.0,
        divine_threshold: float = 1.0,
    ) -> tuple[list[DeferredItem], list[DeferredItem]]:
        """Record high-value items seen in a Ritual altar scan.

        Returns:
            (pending_other_altars, returned_in_current_altar)
            - pending_other_altars: pending deferred items NOT present in this altar (worth rerolling for).
            - returned_in_current_altar: pending items from an earlier altar that reappeared right now!
        """
        now = time.time()
        altar_sig = "|".join(
            sorted(f"{d.col},{d.row}:{d.entry.name}:{d.stack_size}" for d in detections)
        )
        present_names = {d.entry.name for d in detections}
        returned: list[DeferredItem] = []
        changed = False

        # First check which already-pending items reappeared in a DIFFERENT altar
        by_name: dict[str, DeferredItem] = {
            it.name: it for it in self.items if it.status == "pending"
        }

        for det in detections:
            is_notable = (
                det.total_divine >= divine_threshold
                or det.total_exalted >= min_track_exalted
            )
            if not is_notable:
                continue

            existing = by_name.get(det.entry.name)
            if existing is not None:
                existing.exalted_value = max(existing.exalted_value, det.total_exalted)
                existing.divine_value = max(existing.divine_value, det.total_divine)
                if altar_sig and existing.last_altar_sig != altar_sig:
                    existing.times_seen += 1
                    existing.last_seen = now
                    existing.last_altar_sig = altar_sig
                    returned.append(existing)
                    changed = True
                elif existing.times_seen >= 2:
                    returned.append(existing)
            else:
                new_item = DeferredItem(
                    name=det.entry.name,
                    category=det.entry.category,
                    exalted_value=det.total_exalted,
                    divine_value=det.total_divine,
                    first_seen=now,
                    last_seen=now,
                    times_seen=1,
                    status="pending",
                    last_altar_sig=altar_sig,
                )
                self.items.append(new_item)
                by_name[new_item.name] = new_item
                changed = True

        # Keep at most 40 historical records so file stays compact
        if len(self.items) > 40:
            pending = [it for it in self.items if it.status == "pending"]
            archived = [it for it in self.items if it.status != "pending"][-15:]
            self.items = pending + archived
            changed = True

        if changed:
            self.save()

        # Deduplicate returned list by name
        seen_ret: set[str] = set()
        unique_returned: list[DeferredItem] = []
        for r in sorted(returned, key=lambda x: x.exalted_value, reverse=True):
            if r.name not in seen_ret:
                seen_ret.add(r.name)
                unique_returned.append(r)

        pending_other = [
            it for it in self.pending_items() if it.name not in present_names
        ]
        return pending_other, unique_returned

    def mark_bought(self, name: str) -> bool:
        for it in self.items:
            if it.name == name and it.status == "pending":
                it.status = "bought"
                self.save()
                return True
        return False

    def dismiss(self, name: str) -> bool:
        for it in self.items:
            if it.name == name and it.status == "pending":
                it.status = "dismissed"
                self.save()
                return True
        return False

    def clear_pending(self) -> None:
        self.items = [it for it in self.items if it.status != "pending"]
        self.save()
