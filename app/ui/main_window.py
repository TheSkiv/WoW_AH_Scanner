"""Main window: dashboard, opportunities, trends, recipes, history, settings."""

from __future__ import annotations

import logging
from pathlib import Path
from datetime import datetime, timezone

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QSystemTrayIcon,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.engine.pricing import data_age_hours
from app.models.money import fmt
from app.models.settings import Settings
from app.services.client import AhLedgerClient
from app.services.history import History
import shutil
import threading

from app.services import updater
from app.services.auctionator import AuctionatorSource, candidate_wow_folders
from app.version import __version__
from app.services.scanner import ItemInfoCache, ScanOutcome, Scanner, reevaluate
from app.strategies.recipes import eligibility, kind_for
from app.ui.detail import DetailPanel
from app.ui.models import SORT_ROLE, KindFilterProxy, ListModel, OpportunityModel, local_time
from app.ui.settings_page import SettingsPage
from app.utils import paths

log = logging.getLogger(__name__)

ABOUT_HTML = """
<h2>WoW Forever AH Opportunity Scanner</h2>
<p>Read-only market research for the WoW: Forever EU PvP Alliance Auction House.</p>
<ul>
<li>Contacts only the public AHledger API (api.ahledger.com) over HTTPS.</li>
<li>Never asks for a WoW account, never reads game files or memory, never automates the game.</li>
<li>Never buys, bids, cancels or lists anything. All trading is done by you, in-game.</li>
<li>All local data stays in: <code>{base}</code></li>
</ul>
<p>Version {version}. Updates install automatically when enabled in Settings.</p>
<p>Prices from <a href="https://ahledger.com/markets/forever/pvp/alliance/eu" rel="nofollow">AHledger</a>.</p>
<p>Figures marked <i>Estimate</i> depend on assumptions shown in each opportunity. Profits are expected values,
not results: the app does not trade.</p>
"""


class UpdateSignals(QObject):
    ready = Signal(str, str)   # installer path, version
    failed = Signal(str)
    status = Signal(str)       # progress text for the Update button area


class ScanWorker(QObject):
    progress = Signal(str, int, int)
    activity = Signal(bool)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, scanner: Scanner):
        super().__init__()
        self.scanner = scanner

    @Slot()
    def run(self):
        try:
            out = self.scanner.scan(lambda m, d, t: self.progress.emit(m, d, t))
            self.finished.emit(out)
        except Exception as e:  # never let a scan crash the app
            log.exception("scan failed")
            self.failed.emit(f"{e.__class__.__name__}: {e}")


def card(title: str) -> tuple[QFrame, QLabel]:
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(12, 8, 12, 8)
    t = QLabel(title)
    t.setObjectName("cardTitle")
    v = QLabel("–")
    v.setObjectName("cardValue")
    lay.addWidget(t)
    lay.addWidget(v)
    return f, v


STYLE = """
QFrame#card { background: palette(base); border: 1px solid palette(mid); border-radius: 8px; }
QLabel#cardTitle { color: palette(placeholder-text); font-size: 11px; }
QLabel#cardValue { font-size: 17px; font-weight: 600; }
QLabel#banner { padding: 6px 10px; border-radius: 6px; }
"""


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, history: History, item_cache: ItemInfoCache, icon: QIcon | None = None):
        super().__init__()
        self.settings = settings
        self.history = history
        self.item_cache = item_cache
        self.client = self._make_client()
        self.auc = AuctionatorSource()
        if not settings.wow_folder:
            found = candidate_wow_folders()
            if found:
                settings.wow_folder = str(found[0])
                settings.save(paths.config_file())
        self.last: ScanOutcome | None = None
        self.thread: QThread | None = None
        self.worker: ScanWorker | None = None
        self.closing = False

        self.setWindowTitle(f"WoW Forever AH Scanner {__version__} — PvP Alliance EU")
        if icon:
            self.setWindowIcon(icon)
        self.resize(1400, 860)
        self.setStyleSheet(STYLE)

        central = QWidget()
        root = QVBoxLayout(central)

        # --- header: cards ---
        grid = QGridLayout()
        names = ["Total bankroll", "Available capital", "Reserved cash", "Opportunities",
                 "Last successful update", "Market data age", "Your Auctionator scan", "Scanner status"]
        self.cards: dict[str, QLabel] = {}
        for i, n in enumerate(names):
            f, v = card(n)
            self.cards[n] = v
            grid.addWidget(f, 0, i)
        root.addLayout(grid)

        # --- controls ---
        bar = QHBoxLayout()
        self.scan_btn = QPushButton("Scan now")
        self.scan_btn.clicked.connect(self.start_scan)
        self.auto = QCheckBox("Scan automatically while open")
        self.auto.setChecked(True)
        self.auto.toggled.connect(self._update_timer)
        self.next_label = QLabel("")
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(260)
        self.progress.setVisible(False)
        self.download_label = QLabel("")
        bar.addWidget(self.scan_btn)
        self.update_btn = QPushButton("Update")
        self.update_btn.setToolTip("Check GitHub for a newer version and install it now")
        self.update_btn.clicked.connect(lambda: self.check_for_update(manual=True))
        bar.addWidget(self.update_btn)
        self.version_badge = QLabel(f"v{__version__}")
        self.version_badge.setToolTip("Installed version")
        self.version_badge.setStyleSheet("color: palette(placeholder-text); padding: 0 6px;")
        bar.addWidget(self.version_badge)
        bar.addWidget(self.auto)
        bar.addWidget(self.next_label)
        bar.addStretch()
        bar.addWidget(self.download_label)
        bar.addWidget(self.progress)
        root.addLayout(bar)

        self.banner = QLabel("")
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        root.addWidget(self.banner)

        # --- tabs ---
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_opportunities_tab(), "Opportunities")
        self.tabs.addTab(self._build_trends_tab(), "Market trends")
        self.tabs.addTab(self._build_recipes_tab(), "Recipes")
        self.tabs.addTab(self._build_history_tab(), "History")
        self.settings_page = SettingsPage(settings)
        self.settings_page.saved.connect(self.apply_settings)
        self.tabs.addTab(self.settings_page, "Settings")
        about = QTextBrowser()
        about.setOpenExternalLinks(True)
        about.setHtml(ABOUT_HTML.format(base=paths.base_dir(), version=__version__))
        self.tabs.addTab(about, "About")
        root.addWidget(self.tabs, 1)
        self.setCentralWidget(central)

        attribution = QLabel('Prices from <a href="https://ahledger.com/markets/forever/pvp/alliance/eu">AHledger</a>')
        attribution.setOpenExternalLinks(True)
        self.version_label = QLabel(f"Version {__version__}")
        self.statusBar().addPermanentWidget(self.version_label)
        self.statusBar().addPermanentWidget(attribution)

        self.tray = QSystemTrayIcon(icon or QIcon(), self) if QSystemTrayIcon.isSystemTrayAvailable() else None
        if self.tray:
            self.tray.setToolTip("WoW Forever AH Scanner")
            self.tray.messageClicked.connect(self._raise)
            self.tray.show()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.start_scan)
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._refresh_header)
        self.tick.start(30_000)
        self.auc_timer = QTimer(self)
        self.auc_timer.timeout.connect(self._check_auctionator)
        self.auc_timer.start(10_000)
        self._check_auctionator(initial=True)
        self._setup_updates()

        self._refresh_header()
        self._refresh_history()
        self._update_timer()
        QTimer.singleShot(500, self.start_scan)

    # --- construction helpers ---------------------------------------------------------
    def _build_opportunities_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("Strategy:"))
        self.kind_filter = QComboBox()
        self.kind_filter.addItems(["All", "Flip", "Smelting", "Crafting"])
        self.kind_filter.currentTextChanged.connect(
            lambda t: self.proxy.set_kind(None if t == "All" else t))
        top.addWidget(self.kind_filter)
        self.show_unfunded = QCheckBox("Also show viable trades that don't fit the remaining capital")
        self.show_unfunded.toggled.connect(self._fill_opportunities)
        top.addWidget(self.show_unfunded)
        top.addStretch()
        lay.addLayout(top)

        self.model = OpportunityModel()
        self.proxy = KindFilterProxy()
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.selectionModel().selectionChanged.connect(self._show_detail)
        self.empty_label = QLabel("")
        self.empty_label.setWordWrap(True)
        self.detail = DetailPanel()
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(self.table)
        ll.addWidget(self.empty_label)
        split.addWidget(left)
        split.addWidget(self.detail)
        split.setSizes([900, 500])
        lay.addWidget(split, 1)
        return w

    def _build_trends_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        note = QLabel("AHledger signals: items trading under their 30-day average. None of them has a tested "
                      "track record yet on this new market, so they are trend information, not buy advice.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.signals_model = ListModel(["Item", "Firing now", "Still falling", "Tested", "Hit rate",
                                        "Median", "30-day average", "Listed", "Sold/day"])
        v = QTableView()
        v.setModel(self.signals_model)
        v.setSortingEnabled(False)
        v.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        v.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        lay.addWidget(v)
        return w

    def _build_recipes_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        note = QLabel("Recipes you are skilled enough for. Tick the ones you have actually learned "
                      "(AHledger can't tell which recipes are trainer-taught and which are drops).")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.recipe_table = QTableWidget(0, 4)
        self.recipe_table.setHorizontalHeaderLabels(["Known", "Recipe", "Profession", "Skill"])
        self.recipe_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.recipe_table.itemChanged.connect(self._recipe_toggled)
        lay.addWidget(self.recipe_table)
        return w

    def _build_history_tab(self) -> QWidget:
        outer = QWidget()
        lay = QVBoxLayout(outer)
        self.archive_label = QLabel("")
        self.archive_label.setWordWrap(True)
        lay.addWidget(self.archive_label)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)
        self.scans_model = ListModel(["#", "Started", "Prices as of", "Status", "Opportunities",
                                      "Rejected", "Requests", "Notes"])
        self.past_model = ListModel(["Scan", "Type", "Item", "Buy", "Est. resale", "Est. profit", "ROI", "Qty",
                                     "Risk", "Later median", "Later cheapest"])
        self.gone_model = ListModel(["Last seen", "Key", "Item"])
        self.postings_model = ListModel(["Posted", "Item", "Quantity", "Buyout per unit", "Total"])
        for model, title in ((self.past_model, "Detected opportunities (estimate vs later price)"),
                             (self.scans_model, "Scans"), (self.gone_model, "Disappeared"),
                             (self.postings_model, "My postings (Auctionator)")):
            v = QTableView()
            v.setModel(model)
            v.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            v.horizontalHeader().setStretchLastSection(True)
            tabs.addTab(v, title)
        return outer

    # --- scanning ------------------------------------------------------------------------
    def _make_client(self) -> AhLedgerClient:
        return AhLedgerClient(self.settings.api_key)

    def _update_timer(self) -> None:
        self.timer.stop()
        if self.auto.isChecked():
            self.timer.start(self.settings.scan_interval_minutes * 60_000)
            self.next_label.setText(f"every {self.settings.scan_interval_minutes} min")
        else:
            self.next_label.setText("")

    def start_scan(self) -> None:
        if self.thread is not None or self.closing:
            return
        self.client.cancel_event.clear()
        auc = self.auc.data if self.settings.use_auctionator else None
        scanner = Scanner(self.client, self.settings, self.item_cache, auc)
        self.thread = QThread(self)
        self.worker = ScanWorker(scanner)
        self.worker.moveToThread(self.thread)
        self.client.on_activity = lambda busy, _p: self.worker.activity.emit(busy)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.activity.connect(self._on_activity)
        self.worker.finished.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.finished.connect(self.thread.quit)
        self.worker.failed.connect(self.thread.quit)
        self.thread.finished.connect(self._thread_done)
        self.scan_btn.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.cards["Scanner status"].setText("Scanning…")
        self.thread.start()

    @Slot(str, int, int)
    def _on_progress(self, msg: str, done: int, total: int) -> None:
        self.statusBar().showMessage(msg)
        if total > 1:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
        else:
            self.progress.setRange(0, 0)

    @Slot(bool)
    def _on_activity(self, busy: bool) -> None:
        self.download_label.setText("⬇ Downloading market data from AHledger…" if busy else "")

    @Slot(object)
    def _on_finished(self, out: ScanOutcome) -> None:
        self.last = out
        rec = self.history.record(out)
        self.history.remember_names(out.data.names)
        self._fill_opportunities()
        self._fill_trends()
        self._fill_recipes()
        self._refresh_history()
        self._refresh_header()
        res = out.result
        if res.blocked_reason:
            self._banner(res.blocked_reason, error=True)
        elif out.errors:
            failed = sorted({k.split(":")[0] for k in out.errors})
            self._banner("Some data was unavailable this scan (" + ", ".join(failed) +
                         "). Affected items were skipped, never estimated.", error=False)
        else:
            self.banner.setVisible(False)
        self.statusBar().showMessage(
            f"Scan finished: {len(res.opportunities)} opportunities, {len(res.rejections)} rejected, "
            f"{out.requests} requests", 15_000)
        # Notify only about opportunities not already notified at (about) the same price.
        self._notify(res.opportunities)

    @Slot(str)
    def _on_failed(self, msg: str) -> None:
        self._banner(f"Scan failed: {msg}. Details are in the log file.", error=True)
        self.cards["Scanner status"].setText("Error")

    @Slot()
    def _thread_done(self) -> None:
        if self.worker:
            self.worker.deleteLater()
        if self.thread:
            self.thread.deleteLater()
        self.thread = None
        self.worker = None
        self.scan_btn.setEnabled(True)
        self.progress.setVisible(False)
        self.download_label.setText("")
        if self.cards["Scanner status"].text() == "Scanning…":
            self.cards["Scanner status"].setText("Idle" if not self.auto.isChecked() else "Waiting for next scan")
        if getattr(self, "pending_update", None):
            QTimer.singleShot(0, self._apply_pending_update)

    def _notify(self, opps) -> None:
        if not self.settings.notify_new_opportunities or not self.tray:
            return
        fresh = self.history.to_notify(opps)
        if not fresh:
            return
        self.history.mark_notified(fresh)
        top = fresh[0]
        more = f" (+{len(fresh) - 1} more)" if len(fresh) > 1 else ""
        self.tray.showMessage("New AH opportunity",
                              f"{top.kind.value}: {top.name} — profit {fmt(top.net_profit)}, ROI {top.roi:.0%}{more}",
                              QSystemTrayIcon.Information, 10_000)

    def _raise(self) -> None:
        self.showNormal()
        self.activateWindow()

    # --- views ---------------------------------------------------------------------------
    def _banner(self, text: str, *, error: bool) -> None:
        self.banner.setText(text)
        self.banner.setStyleSheet("background:#fdecea;color:#8a1c1c;" if error else
                                  "background:#fff4e5;color:#6b4100;")
        self.banner.setVisible(True)

    def _fill_opportunities(self) -> None:
        if not self.last:
            return
        res = self.last.result
        rows = list(res.opportunities)
        if self.show_unfunded.isChecked():
            rows += res.unallocated
        self.model.set_rows(rows)
        self.table.sortByColumn(5, Qt.DescendingOrder)  # net profit
        self.detail.clear()
        if not rows:
            self.empty_label.setText(
                res.blocked_reason or
                "No trade passes every filter right now. That is a normal result: the scanner only shows "
                f"opportunities with at least {self.settings.min_roi_bp / 100:g} % net ROI after all costs. "
                f"({len(res.rejections)} candidates were examined and rejected.)")
            self.empty_label.setVisible(True)
        else:
            self.empty_label.setVisible(False)

    def _show_detail(self) -> None:
        idx = self.table.selectionModel().selectedRows()
        if not idx:
            return
        o = self.proxy.data(idx[0], Qt.UserRole)
        if o is not None:
            self.detail.show_opportunity(o, self.last.data if self.last else None,
                                         self.history.price_series(o.item_id))

    def _fill_trends(self) -> None:
        sigs = self.last.data.signals if self.last else []
        self.signals_model.set_rows([
            (s.name, "yes" if s.firing_now else "no", "yes" if s.falling_now else "no",
             "yes" if s.tested else "no", f"{s.hit_rate:.0%}" if s.hit_rate is not None else "n/a",
             fmt(s.median), fmt(int(s.base)) if s.base is not None else "n/a",
             s.listed, f"{s.per_day:,.1f}" if s.per_day is not None else "n/a")
            for s in sorted(sigs, key=lambda s: (not s.firing_now, s.falling_now, s.name))])

    def _fill_recipes(self) -> None:
        if not self.last or not self.last.data.recipes:
            return
        self.recipe_table.blockSignals(True)
        rows = []
        probe = self.settings.__class__(**{**self.settings.__dict__, "only_known_recipes": False})
        for recipes in self.last.data.recipes.values():
            for r in recipes:
                if eligibility(r, probe) is None:
                    rows.append(r)
        rows.sort(key=lambda r: (r.profession, r.skill_required, r.name))
        self.recipe_table.setRowCount(len(rows))
        known = set(self.settings.known_recipes)
        for i, r in enumerate(rows):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Checked if r.spell_id in known else Qt.Unchecked)
            chk.setData(Qt.UserRole, r.spell_id)
            self.recipe_table.setItem(i, 0, chk)
            self.recipe_table.setItem(i, 1, QTableWidgetItem(r.name))
            self.recipe_table.setItem(i, 2, QTableWidgetItem(kind_for(r).value))
            sk = QTableWidgetItem(str(r.skill_required))
            sk.setData(Qt.DisplayRole, r.skill_required)
            self.recipe_table.setItem(i, 3, sk)
        self.recipe_table.blockSignals(False)

    def _recipe_toggled(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        sid = item.data(Qt.UserRole)
        known = set(self.settings.known_recipes)
        if item.checkState() == Qt.Checked:
            known.add(sid)
        else:
            known.discard(sid)
        self.settings.known_recipes = sorted(known)
        self.settings.save(paths.config_file())

    # --- self-update ------------------------------------------------------------------
    def _setup_updates(self) -> None:
        self.pending_update: tuple[str, str] | None = None
        self._update_busy = False
        self.update_signals = UpdateSignals()
        self.update_signals.ready.connect(self._update_ready)
        self.update_signals.failed.connect(self._update_failed)
        self.update_signals.status.connect(self._update_status)
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self.check_for_update)
        if updater.updates_enabled():
            updater.cleanup(paths.data_dir() / "updates")
            self.update_timer.start(60 * 60_000)
            QTimer.singleShot(60_000, self.check_for_update)

    def check_for_update(self, manual: bool = False) -> None:
        """Automatic (hourly, if enabled) or manual (Update button) update check."""
        if self._update_busy or self.pending_update or self.closing:
            return
        if not manual and not self.settings.auto_update:
            return
        self._update_busy = True
        self.update_btn.setEnabled(False)
        if manual:
            self._update_status("Checking for updates…")
        folder = paths.data_dir() / "updates"
        can_install = updater.updates_enabled()

        def work():
            try:
                upd = updater.check()
                if upd is None:
                    if manual:
                        self.update_signals.status.emit(f"You have the latest version ({__version__}).")
                elif not can_install:
                    self.update_signals.status.emit(
                        f"Version {upd.version} is available. Running from source: update with git instead.")
                else:
                    self.update_signals.status.emit(f"Downloading version {upd.version}…")
                    path = updater.download(upd, folder)
                    self.update_signals.ready.emit(str(path), upd.version)
            except Exception as e:  # network trouble must never disturb the app
                self.update_signals.failed.emit(f"{e.__class__.__name__}: {e}" if not manual else str(e))
            finally:
                self._update_busy = False

        threading.Thread(target=work, daemon=True).start()

    @Slot(str)
    def _update_status(self, text: str) -> None:
        self.statusBar().showMessage(text, 15_000)
        self.version_label.setText(f"Version {__version__}")
        if not self.pending_update and not text.startswith(("Checking", "Downloading")):
            self.update_btn.setEnabled(True)

    @Slot(str)
    def _update_failed(self, text: str) -> None:
        log.warning("update check failed: %s", text)
        self.update_btn.setEnabled(True)
        self.statusBar().showMessage(f"Update check failed: {text}", 15_000)

    @Slot(str, str)
    def _update_ready(self, path: str, version: str) -> None:
        self.pending_update = (path, version)
        self._apply_pending_update()

    def _apply_pending_update(self) -> None:
        if not self.pending_update or self.closing:
            return
        if self.thread is not None:  # wait for a running scan to finish
            self.statusBar().showMessage(
                f"Version {self.pending_update[1]} downloaded; it installs when the current scan finishes.", 30_000)
            return
        path, version = self.pending_update
        self.version_label.setText(f"Version {__version__} → installing {version}")
        log.info("installing update %s from %s", version, path)
        try:
            backups = paths.data_dir() / "backups"
            self.history.backup(backups, f"before-{version}")
            if paths.config_file().exists():
                shutil.copy2(paths.config_file(), backups / f"settings-before-{version}.json")
        except OSError as e:
            log.error("backup before update failed: %s", e)
            self.pending_update = None
            return  # never update without a backup
        self._banner(f"Installing version {version}. The scanner will restart in a few seconds.", error=False)
        try:
            updater.launch_installer(Path(path))
        except OSError as e:
            log.error("could not start installer: %s", e)
            self.pending_update = None
            return
        QTimer.singleShot(1500, self.close)

    def _check_auctionator(self, initial: bool = False) -> None:
        """Reload Auctionator.lua when WoW rewrites it; re-score without downloading."""
        if not self.settings.use_auctionator:
            self.cards["Your Auctionator scan"].setText("off")
            return
        changed = self.auc.refresh(self.settings.wow_folder, self.settings.auctionator_realm)
        self._refresh_auctionator_card()
        if not changed:
            return
        if self.auc.data is not None and self.auc.data.items:
            rows, new_posts = self.history.archive_auctionator(self.auc.data)
            log.info("archived %d own price rows, %d new postings", rows, new_posts)
        self._fill_postings()
        self._refresh_history()
        if initial or self.last is None or self.thread is not None or not self.last.data.prices:
            return
        res = reevaluate(self.last.data, self.auc.data, self.settings, datetime.now(timezone.utc))
        log.info("recalculated with your Auctionator scan (%s): %d prices from Auctionator, %d opportunities: %s",
                 self.auc.data.full_scan_time,
                 sum(1 for v in self.last.data.price_source.values() if v == "Auctionator"),
                 len(res.opportunities),
                 "; ".join(f"{o.name} buy {o.buy_price} resale {o.resale_price} "
                           f"[{self.last.data.price_source.get(o.item_id, 'AHledger')}]" for o in res.opportunities[:10]))
        self.last.result = res
        self._fill_opportunities()
        self._refresh_header()
        n = sum(1 for v in self.last.data.price_source.values() if v == "Auctionator")
        self.statusBar().showMessage(f"Your Auctionator scan was updated: {n} prices refreshed, "
                                     f"{len(res.opportunities)} opportunities.", 15_000)
        self._notify(res.opportunities)

    def _refresh_auctionator_card(self) -> None:
        card = self.cards["Your Auctionator scan"]
        d = self.auc.data
        if d is None or not d.items:
            card.setText("not found")
            card.setToolTip(self.auc.error or "")
            card.setStyleSheet("color:#b26a00;")
            return
        when = d.full_scan_time or d.file_time
        age = data_age_hours(when, datetime.now(timezone.utc)) or 0
        card.setText(f"{local_time(when)} ({age * 60:.0f} min)" if age < 2 else f"{local_time(when)} ({age:.0f} h)")
        card.setToolTip(f"{len(d.items):,} items, {len(d.gear):,} gear variants from {d.path}")
        card.setStyleSheet("color:#2e7d32;" if age <= self.settings.max_data_age_hours else "")

    def _fill_postings(self) -> None:
        """All postings ever seen in Auctionator (the archive outlives Auctionator's own list)."""
        self.postings_model.set_rows([
            (local_time(datetime.fromisoformat(r[0])), r[1], r[2], fmt(r[3]), fmt(r[3] * r[2]))
            for r in self.history.archived_postings()])

    def _refresh_history(self) -> None:
        self.scans_model.set_rows([
            (r[0], local_time(datetime.fromisoformat(r[1])),
             local_time(datetime.fromisoformat(r[2])) if r[2] else "n/a", r[3], r[4], r[5], r[6], r[7] or "")
            for r in self.history.scans()])
        self.past_model.set_rows([
            (local_time(datetime.fromisoformat(r[0])), r[1], r[2], fmt(r[3]), fmt(r[4]), fmt(r[5]),
             f"{r[6] / 100:.1f} %", r[7], r[8], fmt(r[9]) if r[9] is not None else "pending",
             fmt(r[10]) if r[10] is not None else "pending")
            for r in self.history.opportunities()])
        self.gone_model.set_rows([(local_time(datetime.fromisoformat(r[0])), r[1], r[2])
                                  for r in self.history.disappeared_list()])
        a = self.history.archive_summary()
        since = a["first_day"] or (a["first_scan"] or "")[:10] or "today"
        self.archive_label.setText(
            f"History is kept indefinitely (since {since}): {a['scans']:,} scans, "
            f"{a['price_rows']:,} daily prices for {a['items']:,} items from your Auctionator scans, "
            f"{a['postings']:,} postings. Stored in {paths.history_db()}; a backup is made before every update.")

    def _refresh_header(self) -> None:
        s = self.settings
        self.cards["Total bankroll"].setText(fmt(s.bankroll))
        self.cards["Available capital"].setText(fmt(s.available_capital))
        self.cards["Reserved cash"].setText(fmt(s.cash_reserve))
        res = self.last.result if self.last else None
        used = sum(o.total_investment for o in res.opportunities) if res else 0
        self.cards["Opportunities"].setText(f"{len(res.opportunities)} · {fmt(used)} allocated" if res else "–")
        last = self.history.last_success()
        self.cards["Last successful update"].setText(local_time(datetime.fromisoformat(last[0])) if last else "never")
        as_of = self.last.data.prices_as_of if self.last else (
            datetime.fromisoformat(last[1]) if last and last[1] else None)
        age = data_age_hours(as_of, datetime.now(timezone.utc))
        if age is None:
            self.cards["Market data age"].setText("unknown")
            self.cards["Market data age"].setStyleSheet("")
        else:
            stale = age > s.max_data_age_hours
            self.cards["Market data age"].setText(f"{age * 60:.0f} min" + (" — STALE" if stale else "")
                                                  if age < 2 else f"{age:.1f} h" + (" — STALE" if stale else ""))
            self.cards["Market data age"].setStyleSheet("color:#c62828;" if stale else "color:#2e7d32;")
        if self.thread is None:
            self.cards["Scanner status"].setText("Auto-scan on" if self.auto.isChecked() else "Manual")

    # --- settings and shutdown ------------------------------------------------------------
    def apply_settings(self, s: Settings) -> None:
        key_changed = s.api_key != self.settings.api_key
        self.settings = s
        s.save(paths.config_file())
        self.auc = AuctionatorSource()
        self._check_auctionator(initial=True)
        if key_changed and self.thread is None:
            self.client = self._make_client()
        self._update_timer()
        self._refresh_header()
        self.statusBar().showMessage("Settings saved. They apply from the next scan.", 8000)
        if self.thread is None:
            self.start_scan()

    def closeEvent(self, event) -> None:
        self.closing = True
        self.timer.stop()
        self.tick.stop()
        self.auc_timer.stop()
        self.update_timer.stop()
        self.client.cancel()
        if self.thread is not None:
            self.thread.quit()
            self.thread.wait(3_000)  # main() force-exits if a request is still in flight
        if self.tray:
            self.tray.hide()
        event.accept()
