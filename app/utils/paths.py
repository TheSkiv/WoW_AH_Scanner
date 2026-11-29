"""Where the app keeps its files.

Installed (frozen) build: %LOCALAPPDATA%\\WoW_AH_Scanner\\{config,data}
Running from source:      <repo>/config and <repo>/data
Everything the app writes stays inside these two folders."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "WoW_AH_Scanner"


def base_dir() -> Path:
    override = os.environ.get("WOW_AH_SCANNER_HOME")
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(root) / APP_NAME
    return Path(__file__).resolve().parents[2]


def config_file() -> Path:
    return base_dir() / "config" / "settings.json"


def data_dir() -> Path:
    return base_dir() / "data"


def cache_dir() -> Path:
    return data_dir() / "market_cache"


def history_db() -> Path:
    return data_dir() / "history" / "history.db"


def log_dir() -> Path:
    return data_dir() / "logs"


def resource(rel: str) -> Path:
    """Bundled read-only resource (icons) for both source and frozen runs."""
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    return root / rel


def ensure_dirs() -> None:
    for d in (config_file().parent, cache_dir(), history_db().parent, log_dir()):
        d.mkdir(parents=True, exist_ok=True)
