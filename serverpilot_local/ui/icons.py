"""Bundled vector icons used by the Qt interface."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QIcon, QPixmap


def _icons_directory() -> Path:
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root) / "assets" / "icons"
    return Path(__file__).resolve().parents[2] / "assets" / "icons"


def ui_icon(name: str) -> QIcon:
    return QIcon(str(_icons_directory() / f"{name}.svg"))


def ui_pixmap(name: str, size: int) -> QPixmap:
    return ui_icon(name).pixmap(size, size)
