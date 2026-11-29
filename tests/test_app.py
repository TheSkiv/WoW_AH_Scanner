"""Application tests: real window, offscreen, with a fake market data source."""

import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QCoreApplication, QEvent, Qt  # noqa: E402

from app.models.settings import Settings  # noqa: E402
from app.services.history import History  # noqa: E402
from app.services.scanner import ItemInfoCache  # noqa: E402
from tests.test_services import FakeClient  # noqa: E402

APP_DIR = Path(__file__).resolve().parents[1] / "app"


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("WOW_AH_SCANNER_HOME", str(tmp_path))
    from app.ui import main_window

    now = datetime.now(timezone.utc)
    monkeypatch.setattr(main_window.MainWindow, "_make_client", lambda self: FakeClient(now=now))
    hist = History(tmp_path / "h.db")
    win = main_window.MainWindow(Settings(), hist, ItemInfoCache(tmp_path / "items.json"))
    yield win
    win.close()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    QCoreApplication.processEvents()
    hist.close()


def wait_for(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_manual_scan_updates_results_and_history(window):
    window.start_scan()
    assert wait_for(lambda: window.last is not None and window.thread is None)
    assert window.model.rowCount() >= 2
    assert {o.kind.value for o in window.model.rows} >= {"Flip", "Smelting"}
    assert len(window.history.scans()) == 1
    assert window.cards["Opportunities"].text().startswith(str(len(window.last.result.opportunities)))
    # detail view shows the full calculation
    window.table.selectRow(0)
    QCoreApplication.processEvents()
    html = window.detail.text.toHtml()
    assert "Calculation" in html and "Net profit" in html
    # strategy filter
    window.kind_filter.setCurrentText("Smelting")
    assert all(window.proxy.data(window.proxy.index(r, 0)) == "Smelting" for r in range(window.proxy.rowCount()))


def test_second_scan_saves_more_history(window):
    window.start_scan()
    assert wait_for(lambda: window.last is not None and window.thread is None)
    # the app's own start-up scan may also have run (slow machines): count from here
    n = len(window.history.scans())
    window.start_scan()
    assert wait_for(lambda: len(window.history.scans()) > n and window.thread is None)


def test_automatic_scanning_timer(window):
    assert window.timer.isActive()
    assert window.timer.interval() == 60 * 60_000
    window.auto.setChecked(False)
    assert not window.timer.isActive()
    window.auto.setChecked(True)
    assert window.timer.isActive()


def test_closing_stops_scanning(window):
    window.close()
    assert not window.timer.isActive()
    window.start_scan()  # ignored once closing
    assert window.thread is None


def test_settings_save_and_reload(window, tmp_path):
    window.settings_page.min_roi.setValue(30)
    window.settings_page.save()
    assert window.settings.min_roi_bp == 3000
    assert Settings.load(tmp_path / "config" / "settings.json").min_roi_bp == 3000


def test_recipes_can_be_marked_known(window):
    window.start_scan()
    assert wait_for(lambda: window.last is not None and window.thread is None)
    t = window.recipe_table
    names = [t.item(r, 1).text() for r in range(t.rowCount())]
    assert "Smelt Iron" in names and "Smelt Dark Iron" not in names
    row = names.index("Smelt Iron")
    t.item(row, 0).setCheckState(Qt.Checked)
    assert 3307 in window.settings.known_recipes


def test_no_trading_or_foreign_network_code():
    """The app can only issue GET requests to api.ahledger.com and never touches the game."""
    src = "\n".join(p.read_text(encoding="utf-8") for p in APP_DIR.rglob("*.py"))
    assert not re.search(r"\.(post|put|patch|delete)\(", src)
    assert "session.get(" in src
    hosts = set(re.findall(r"https?://([a-zA-Z0-9.-]+)", src))
    assert hosts <= {"api.ahledger.com", "ahledger.com",               # market data
                     "api.github.com", "github.com",                   # app updates
                     "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
    for forbidden in ("ReadProcessMemory", "WriteProcessMemory", "pyautogui", "pynput", "keyboard.press",
                      "SendInput", "pywinauto"):
        assert forbidden not in src
    # Game files are only ever read: the Auctionator reader has no way to write.
    reader = (APP_DIR / "services" / "auctionator.py").read_text(encoding="utf-8")
    reader += (APP_DIR / "services" / "luasv.py").read_text(encoding="utf-8")
    for w in ("write_bytes", "write_text", "open(", ".unlink(", "shutil", "os.remove", "rename("):
        assert w not in reader


def test_version_shown_and_update_button(window, monkeypatch):
    from app.services import updater
    from app.version import __version__
    assert __version__ in window.windowTitle()
    assert __version__ in window.version_label.text()
    monkeypatch.setattr(updater, "check", lambda *a, **k: None)
    window.update_btn.click()
    assert wait_for(lambda: "latest version" in window.statusBar().currentMessage())
    assert window.update_btn.isEnabled()


def test_update_button_reports_failure(window, monkeypatch):
    from app.services import updater

    def boom(*a, **k):
        raise updater.UpdateError("GitHub answered HTTP 503")
    monkeypatch.setattr(updater, "check", boom)
    window.update_btn.click()
    assert wait_for(lambda: "Update check failed" in window.statusBar().currentMessage())
    assert window.update_btn.isEnabled()
