"""GUI resource helpers for loading bundled application icons."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QIcon


def get_asset_path(filename: str) -> Path:
    """Resolve an asset path in frozen PyInstaller or source layouts."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass_path = Path(sys._MEIPASS) / "pdf_cloner" / "assets" / filename
        if meipass_path.is_file():
            return meipass_path
    return Path(__file__).resolve().parent.parent / "assets" / filename


def load_app_icon() -> QIcon:
    """Load the bundled application icon (preferring multi-size ICO, falling back to PNG)."""
    for filename in ("app_icon.ico", "app_icon.png"):
        path = get_asset_path(filename)
        if path.is_file():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    return QIcon()
