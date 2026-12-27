"""PoE 2 1.0 Expedition ('Runeshape Combinations' parchment book) detector & OCR pricer."""

from __future__ import annotations

import base64
import difflib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

from .models import DetectedItem, PriceEntry, ScanZone
from .pricing import PriceCatalog

logger = logging.getLogger(__name__)

# Matches lines like "1x Greater Chaos Orb", "lx Greater Jeweller's Orb", "3x Gemcutter's Prism"
_QTY_ITEM_RE = re.compile(
    r"(?:^|[\s\|\[\]\(\)])(\d{1,3}|[Il])[\s]*[x×]\s+([A-Za-z][A-Za-z'\-\u00C0-\u024F ]{3,})$"
)
_PLAIN_ITEM_RE = re.compile(r"([A-Za-z][A-Za-z'\-\u00C0-\u024F ]{4,})$")

_IGNORE_PREFIXES = (
    "runeshape",
    "skill level",
    "nivel de habilidad",
    "combinaciones",
)

_WINDOWS_OCR_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ImgPath = $env:POE2_OCR_IMG
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.FileAccessMode,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult,Windows.Media.Ocr,ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime] | Out-Null

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($null -eq $ocr) {
        $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
        if ($langs -and $langs.Count -gt 0) {
            $ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langs[0])
        }
    }
    if ($null -eq $ocr) {
        Write-Output '[]'
        exit 0
    }
    $res = Await ($ocr.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $out = @()
    foreach ($line in $res.Lines) {
        $minX = 999999; $minY = 999999; $maxX = 0; $maxY = 0
        foreach ($w in $line.Words) {
            $r = $w.BoundingRect
            if ($r.X -lt $minX) { $minX = $r.X }
            if ($r.Y -lt $minY) { $minY = $r.Y }
            if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
            if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
        }
        if ($maxX -gt $minX -and $maxY -gt $minY) {
            $out += [PSCustomObject]@{
                text = $line.Text
                x = [int][Math]::Round($minX)
                y = [int][Math]::Round($minY)
                w = [int][Math]::Round($maxX - $minX)
                h = [int][Math]::Round($maxY - $minY)
            }
        }
    }
    if ($out.Count -eq 0) {
        Write-Output '[]'
    } else {
        $out | ConvertTo-Json -Compress
    }
} finally {
    $stream.Dispose()
}
"""

_WINDOWS_OCR_B64 = base64.b64encode(_WINDOWS_OCR_PS.encode("utf-16-le")).decode("ascii")


def expedition_book_rect(width: int, height: int) -> tuple[int, int, int, int]:
    """Return (x, y, w, h) of the PoE 2 Expedition 'Runeshape Combinations' parchment list."""
    ui_h = min(float(height), float(width) * (9.0 / 16.0))
    ui_w = ui_h * (16.0 / 9.0)
    x_off = (float(width) - ui_w) * 0.5
    y_off = (float(height) - ui_h) * 0.5

    bx = max(0, int(round(x_off + ui_w * 0.024)))
    by = max(0, int(round(y_off + ui_h * 0.125)))
    bw = min(width - bx, int(round(ui_w * 0.264)))
    bh = min(height - by, int(round(ui_h * 0.545)))
    return (bx, by, max(1, bw), max(1, bh))


def is_expedition_parchment_roi(roi_bgr: np.ndarray) -> bool:
    """Ultra-fast (~0.2ms) check for the warm beige Expedition parchment book."""
    if roi_bgr.size == 0 or roi_bgr.shape[0] < 40 or roi_bgr.shape[1] < 40:
        return False
    sub = roi_bgr[::4, ::4]
    b = sub[:, :, 0].astype(np.float32)
    g = sub[:, :, 1].astype(np.float32)
    r = sub[:, :, 2].astype(np.float32)
    parch = (
        (r > 108.0)
        & (g > 92.0)
        & (b > 62.0)
        & (r > g)
        & (g > b)
        & ((r - b) >= 12.0)
        & ((r - b) <= 78.0)
    )
    return float(parch.mean()) >= 0.38


def is_expedition_book_open(screen_bgr: np.ndarray) -> bool:
    """Return True if the PoE 2 Expedition 'Runeshape Combinations' book is open on screen."""
    H, W = screen_bgr.shape[:2]
    bx, by, bw, bh = expedition_book_rect(W, H)
    if bw < 80 or bh < 80:
        return False
    return is_expedition_parchment_roi(screen_bgr[by : by + bh, bx : bx + bw])


def _prepare_ocr_crop(book_bgr: np.ndarray) -> tuple[np.ndarray, float, int]:
    """Crop the right-side item-name column of the parchment book and enhance contrast for OCR.

    Returns (enhanced_bgr, scale_factor, x_crop_offset).
    """
    bh, bw = book_bgr.shape[:2]
    # Skip the left rune-icon columns (first ~38% of book width) so OCR sees clean right-aligned item text
    x_crop = int(round(bw * 0.38))
    text_roi = book_bgr[:, x_crop:]

    gray = cv2.cvtColor(text_roi, cv2.COLOR_BGR2GRAY)
    # Upscale small resolutions so OCR accuracy stays high on 1080p and 2K
    scale = 2.0 if bh < 750 else 1.5
    up = cv2.resize(
        gray,
        (max(1, int(round(text_roi.shape[1] * scale))), max(1, int(round(bh * scale)))),
        interpolation=cv2.INTER_CUBIC,
    )
    # Enhance dark-ink-on-parchment contrast
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enh = clahe.apply(up)
    # Normalize bright parchment background toward white while keeping dark ink crisp
    enh = np.clip((enh.astype(np.float32) - 55.0) * (255.0 / 135.0), 0, 255).astype(np.uint8)
    return cv2.cvtColor(enh, cv2.COLOR_GRAY2BGR), scale, x_crop


def _ocr_lines_windows(img_bgr: np.ndarray) -> list[tuple[str, int, int, int, int]]:
    """Run Windows 10/11 built-in Windows.Media.Ocr (zero external installs required)."""
    if sys.platform != "win32":
        return []
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="poe2_exp_", suffix=".png")
        os.close(fd)
        cv2.imwrite(tmp_path, img_bgr)

        env = os.environ.copy()
        env["POE2_OCR_IMG"] = tmp_path
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                _WINDOWS_OCR_B64,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8.0,
            env=env,
            creationflags=creationflags,
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            if proc.stderr:
                logger.warning("Windows OCR stderr: %s", proc.stderr.strip()[:300])
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        lines: list[tuple[str, int, int, int, int]] = []
        for row in data:
            txt = str(row.get("text", "")).strip()
            if txt:
                lines.append((txt, int(row["x"]), int(row["y"]), int(row["w"]), int(row["h"])))
        return lines
    except Exception as exc:
        logger.warning("Windows OCR failed: %s", exc)
        return []
    finally:
        if tmp_path:
            try:
                Path(tmp_path).unlink(missing_ok=True)
            except Exception:
                pass


def parse_expedition_row_text(raw_text: str) -> Optional[tuple[int, str]]:
    """Extract (quantity, item_name) from an Expedition Runeshape Combinations text line."""
    txt = re.sub(r"\s+", " ", (raw_text or "").strip())
    if len(txt) < 4:
        return None
    low = txt.lower()
    if any(low.startswith(p) for p in _IGNORE_PREFIXES) or "skill level" in low:
        return None

    m = _QTY_ITEM_RE.search(txt)
    if m:
        raw_qty = m.group(1)
        qty = 1 if raw_qty in ("I", "l") else max(1, int(raw_qty))
        name = m.group(2).strip(" .,:;-|")
        return (qty, name) if len(name) >= 4 else None

    m2 = _PLAIN_ITEM_RE.search(txt)
    if m2:
        name = m2.group(1).strip(" .,:;-|")
        if len(name) >= 5 and " " in name:
            return (1, name)
    return None


def match_expedition_entry(item_name: str, catalog: PriceCatalog) -> Optional[PriceEntry]:
    """Look up an Expedition reward item in PriceCatalog with fuzzy fallback for minor OCR typos."""
    entry = catalog.lookup_by_name(item_name)
    if entry is not None:
        return entry

    # Fuzzy fallback against all catalog names (handles e.g. missing apostrophe or 1-char OCR typo)
    norm = re.sub(r"[^a-z0-9 ]+", "", item_name.lower()).strip()
    if len(norm) < 5:
        return None
    norm_map: dict[str, str] = {}
    for k in catalog._by_name.keys():
        nk = re.sub(r"[^a-z0-9 ]+", "", k).strip()
        if nk:
            norm_map[nk] = k
    if norm in norm_map:
        return catalog.lookup_by_name(norm_map[norm])
    matches = difflib.get_close_matches(norm, list(norm_map.keys()), n=1, cutoff=0.84)
    if matches:
        return catalog.lookup_by_name(norm_map[matches[0]])
    return None


def scan_expedition_book(
    screen_bgr: np.ndarray,
    catalog: PriceCatalog,
    min_exalted: float = 0.0,
    ocr_fn: Optional[Callable[[np.ndarray], list[tuple[str, int, int, int, int]]]] = None,
) -> tuple[ScanZone, list[DetectedItem]]:
    """Detect and price rewards listed in PoE 2's Expedition 'Runeshape Combinations' book."""
    H, W = screen_bgr.shape[:2]
    bx, by, bw, bh = expedition_book_rect(W, H)
    zone = ScanZone(
        name="Expedition",
        x=bx,
        y=by,
        width=bw,
        height=bh,
        cols=1,
        rows=10,
        enabled=True,
        zone_type="expedition",
    )

    if not is_expedition_book_open(screen_bgr):
        return zone, []

    book_bgr = screen_bgr[by : by + bh, bx : bx + bw]
    ocr_img, scale, x_crop = _prepare_ocr_crop(book_bgr)
    runner = ocr_fn or _ocr_lines_windows
    raw_lines = runner(ocr_img)
    if not raw_lines:
        return zone, []

    detections: list[DetectedItem] = []
    seen_y: list[int] = []
    row_idx = 0
    for text, lx, ly, lw, lh in sorted(raw_lines, key=lambda r: r[2]):
        parsed = parse_expedition_row_text(text)
        if parsed is None:
            continue
        qty, item_name = parsed
        entry = match_expedition_entry(item_name, catalog)
        if entry is None:
            continue

        # Map OCR bounding box midpoint back to screen coordinates
        row_cy = by + int(round((ly + lh * 0.5) / scale))
        sh = max(26, int(round(lh / scale)) + 10)
        sy = max(by, row_cy - sh // 2)
        # Avoid duplicate detections on the same row
        if any(abs(row_cy - prev_y) < max(16, int(bh * 0.032)) for prev_y in seen_y):
            continue
        seen_y.append(row_cy)

        badge_w = max(68, int(round(bw * 0.16)))
        sx = min(W - badge_w - 4, bx + bw + 8)
        det = DetectedItem(
            zone_name="Expedition",
            col=0,
            row=row_idx,
            grid_w=1,
            grid_h=1,
            screen_x=sx,
            screen_y=sy,
            screen_w=badge_w,
            screen_h=sh,
            entry=entry,
            confidence=0.95,
            stack_size=qty,
            dimmed=False,
        )
        row_idx += 1
        if det.total_exalted >= min_exalted:
            detections.append(det)

    return zone, detections
