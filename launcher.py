"""Top-level entry point for PyInstaller so poe2_overlay imports as a package."""

from __future__ import annotations

import sys
from pathlib import Path

# Support running directly from repo root without PYTHONPATH
_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.exists() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from poe2_overlay.main import main

if __name__ == "__main__":
    raise SystemExit(main())
