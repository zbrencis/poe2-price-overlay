"""Session loot history and value-per-hour tracker for PoE 2 Price Overlay."""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from .config import default_data_dir
from .models import DetectedItem, SessionScanRecord


class SessionLootTracker:
    """Tracks scanned Ritual / Inventory / Stash value over the current play session."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.log_path = self.data_dir / "session_history.jsonl"
        self.started_at = time.time()
        self.records: list[SessionScanRecord] = []
        self._last_fingerprint: dict[str, tuple[str, float]] = {}

    def record_scan(self, zone_name: str, detections: list[DetectedItem]) -> SessionScanRecord | None:
        """Record a non-empty scan if it differs from the previous scan of the same zone."""
        if not detections:
            return None

        # Fingerprint by sorted (item_name, col, row, stack) to avoid double-counting unchanged screens
        fp = "|".join(
            sorted(f"{d.entry.name}:{d.col},{d.row}x{d.stack_size}" for d in detections)
        )
        now = time.time()
        prev = self._last_fingerprint.get(zone_name)
        if prev is not None and prev[0] == fp and (now - prev[1]) < 30.0:
            return None
        self._last_fingerprint[zone_name] = (fp, now)

        tot_ex = sum(d.total_exalted for d in detections)
        tot_div = sum(d.total_divine for d in detections)
        best = max(detections, key=lambda d: d.total_exalted)

        rec = SessionScanRecord(
            timestamp=now,
            zone_name=zone_name,
            item_count=len(detections),
            total_exalted=tot_ex,
            total_divine=tot_div,
            best_item_name=best.entry.name,
            best_item_exalted=best.total_exalted,
            items_summary=[
                {
                    "name": d.entry.name,
                    "category": d.entry.category,
                    "stack": d.stack_size,
                    "exalted": round(d.total_exalted, 2),
                    "divine": round(d.total_divine, 4),
                }
                for d in sorted(detections, key=lambda x: x.total_exalted, reverse=True)
            ],
        )
        self.records.append(rec)
        self._append_disk(rec)
        return rec

    def _append_disk(self, rec: SessionScanRecord) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec.__dict__, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def summary(self) -> dict:
        elapsed_hours = max(1.0 / 60.0, (time.time() - self.started_at) / 3600.0)
        tot_ex = sum(r.total_exalted for r in self.records)
        tot_div = sum(r.total_divine for r in self.records)
        best_rec = max(self.records, key=lambda r: r.best_item_exalted) if self.records else None
        return {
            "scans": len(self.records),
            "total_exalted": tot_ex,
            "total_divine": tot_div,
            "exalted_per_hour": tot_ex / elapsed_hours if self.records else 0.0,
            "divine_per_hour": tot_div / elapsed_hours if self.records else 0.0,
            "best_item_name": best_rec.best_item_name if best_rec else "—",
            "best_item_exalted": best_rec.best_item_exalted if best_rec else 0.0,
        }

    def clear_session(self) -> None:
        self.records.clear()
        self._last_fingerprint.clear()
        self.started_at = time.time()

    def export_csv(self, output_path: Path) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["timestamp", "zone", "items", "total_exalted", "total_divine", "best_item", "best_exalted"])
            for r in self.records:
                writer.writerow(
                    [
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r.timestamp)),
                        r.zone_name,
                        r.item_count,
                        f"{r.total_exalted:.2f}",
                        f"{r.total_divine:.3f}",
                        r.best_item_name,
                        f"{r.best_item_exalted:.2f}",
                    ]
                )
        return output_path
