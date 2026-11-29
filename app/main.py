"""Entry point. Double-click the installed app (no console window)."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

if __package__ in (None, ""):  # allow `python app/main.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.settings import Settings  # noqa: E402
from app.utils import paths  # noqa: E402

from app.version import __version__ as VERSION  # noqa: E402


def setup_logging() -> None:
    paths.ensure_dirs()
    handler = RotatingFileHandler(paths.log_dir() / "scanner.log", maxBytes=2_000_000, backupCount=3,
                                  encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    def hook(exc_type, exc, tb):
        logging.getLogger("app").critical("Unhandled error", exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook


def load_settings() -> Settings:
    try:
        return Settings.load(paths.config_file())
    except (ValueError, OSError) as e:
        logging.getLogger("app").error("settings unreadable (%s); using defaults", e)
        broken = paths.config_file()
        if broken.exists():  # keep a copy of the user's file; never just lose it
            import shutil
            shutil.copy2(broken, broken.with_suffix(".unreadable.json"))
        return Settings()


def main() -> int:
    setup_logging()
    log = logging.getLogger("app")
    log.info("starting WoW AH Scanner %s, data in %s", VERSION, paths.base_dir())

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from app.services.history import History
    from app.services.scanner import ItemInfoCache
    from app.ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("WoW AH Scanner")
    app.setStyle("Fusion")
    icon_path = paths.resource("assets/icons/app.ico")
    icon = QIcon(str(icon_path)) if icon_path.exists() else None
    if icon:
        app.setWindowIcon(icon)

    settings = load_settings()
    if not paths.config_file().exists():
        settings.save(paths.config_file())
    history = History(paths.history_db())
    items = ItemInfoCache(paths.cache_dir() / "items.json")
    win = MainWindow(settings, history, items, icon)
    win.show()
    code = app.exec()
    still_running = win.thread is not None and win.thread.isRunning()
    # Destroy Qt objects in a defined order before the interpreter shuts down.
    if win.tray:
        win.tray.hide()
    win.deleteLater()
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    history.close()
    log.info("closed (code %s)", code)
    if still_running:
        logging.shutdown()
        os._exit(code)  # a download was still in flight; nothing is left to save
    return code


if __name__ == "__main__":
    sys.exit(main())
