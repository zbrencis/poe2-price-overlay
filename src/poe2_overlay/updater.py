"""In-app 1-click auto-updater backed by GitHub Releases."""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import requests

from . import __version__

logger = logging.getLogger(__name__)

GITHUB_REPO = "zbrencis/poe2-price-overlay"
RELEASES_LATEST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
USER_AGENT = f"PoE2PriceOverlay/{__version__}"


@dataclass
class UpdateInfo:
    """Metadata describing an available GitHub Release update."""

    current_version: str
    latest_version: str
    is_update_available: bool
    release_url: str
    release_notes: str = ""
    installer_name: str = ""
    installer_url: str = ""
    installer_size_bytes: int = 0


def parse_semver(version: str) -> tuple[int, ...]:
    """Parse a version tag like 'v2.1.0' or '2.0.1' into a comparable integer tuple."""
    cleaned = version.strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", cleaned)]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True iff `latest` is strictly newer than `current`."""
    l_t = parse_semver(latest)
    c_t = parse_semver(current)
    max_len = max(len(l_t), len(c_t))
    l_pad = l_t + (0,) * (max_len - len(l_t))
    c_pad = c_t + (0,) * (max_len - len(c_t))
    return l_pad > c_pad


def check_for_update(
    current_version: str = __version__,
    repo: str = GITHUB_REPO,
    timeout: float = 8.0,
) -> UpdateInfo:
    """Query GitHub Releases API for the latest release and Windows Setup.exe asset."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    r = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
        timeout=timeout,
    )
    r.raise_for_status()
    data = r.json()

    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or current_version
    release_url = str(data.get("html_url") or f"https://github.com/{repo}/releases")
    notes = str(data.get("body") or "").strip()

    installer_name = ""
    installer_url = ""
    installer_size = 0
    for asset in data.get("assets", []):
        name = str(asset.get("name") or "")
        dl = str(asset.get("browser_download_url") or "")
        if name.lower().endswith(".exe") and "setup" in name.lower() and dl:
            installer_name = name
            installer_url = dl
            installer_size = int(asset.get("size") or 0)
            break

    return UpdateInfo(
        current_version=current_version,
        latest_version=latest,
        is_update_available=is_newer_version(latest, current_version),
        release_url=release_url,
        release_notes=notes,
        installer_name=installer_name,
        installer_url=installer_url,
        installer_size_bytes=installer_size,
    )


def download_installer(
    info: UpdateInfo,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    timeout: float = 30.0,
) -> Path:
    """Stream the Windows Setup.exe into the system temp folder, reporting (downloaded, total)."""
    if not info.installer_url:
        raise RuntimeError("La release no incluye un instalador .exe para Windows.")

    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", info.installer_name or f"PoE2PriceOverlay-Setup-v{info.latest_version}.exe")
    out_dir = Path(tempfile.gettempdir()) / "PoE2PriceOverlayUpdates"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / safe_name
    tmp_target = target.with_suffix(".exe.part")

    with requests.get(
        info.installer_url,
        headers={"User-Agent": USER_AGENT},
        stream=True,
        timeout=timeout,
    ) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length") or info.installer_size_bytes or 0)
        downloaded = 0
        with tmp_target.open("wb") as fh:
            for chunk in r.iter_content(chunk_size=131072):
                if not chunk:
                    continue
                fh.write(chunk)
                downloaded += len(chunk)
                if progress_cb:
                    progress_cb(downloaded, total)

    if tmp_target.stat().st_size < 1024 * 1024:
        tmp_target.unlink(missing_ok=True)
        raise RuntimeError("El archivo descargado está incompleto o corrupto.")

    if target.exists():
        target.unlink(missing_ok=True)
    tmp_target.rename(target)
    return target


def launch_silent_installer(installer_path: Path) -> None:
    """Launch Inno Setup in silent self-update mode so it replaces files and relaunches the app."""
    if sys.platform != "win32":
        raise RuntimeError("La auto-actualización con Setup.exe solo funciona en Windows.")

    args = [
        str(installer_path),
        "/SILENT",
        "/SP-",
        "/SUPPRESSMSGBOXES",
        "/CLOSEAPPLICATIONS",
        "/NORESTART",
    ]
    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(args, close_fds=True, creationflags=creation_flags)
