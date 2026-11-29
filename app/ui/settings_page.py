"""Settings form. Money is entered in gold, rates in percent."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.models.money import gold
from app.models.settings import Settings


def gold_box(maximum=100_000.0):
    b = QDoubleSpinBox()
    b.setRange(0, maximum)
    b.setDecimals(4)
    b.setSuffix(" g")
    return b


def pct_box(maximum=1000.0, decimals=1):
    b = QDoubleSpinBox()
    b.setRange(0, maximum)
    b.setDecimals(decimals)
    b.setSuffix(" %")
    return b


def int_box(lo, hi, suffix=""):
    b = QSpinBox()
    b.setRange(lo, hi)
    b.setSuffix(suffix)
    return b


class SettingsPage(QWidget):
    saved = Signal(object)  # Settings

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        w = QWidget()
        w.setMaximumWidth(780)
        col = QVBoxLayout(w)

        def group(title):
            g = QGroupBox(title)
            f = QFormLayout(g)
            col.addWidget(g)
            return f

        f = group("Bankroll")
        self.bankroll, self.reserve, self.exposure = gold_box(), gold_box(), gold_box()
        f.addRow("Starting bankroll", self.bankroll)
        f.addRow("Cash reserve", self.reserve)
        f.addRow("Maximum exposure per item", self.exposure)

        f = group("Filters")
        self.min_roi, self.pref_roi = pct_box(), pct_box()
        self.min_sales = QDoubleSpinBox(); self.min_sales.setRange(0, 1e6); self.min_sales.setDecimals(1)
        self.min_sales_craft = QDoubleSpinBox(); self.min_sales_craft.setRange(0, 1e6); self.min_sales_craft.setDecimals(1)
        self.supply = pct_box(100)
        self.max_hold = int_box(1, 24 * 30, " h")
        self.max_age = QDoubleSpinBox(); self.max_age.setRange(0.5, 48); self.max_age.setSuffix(" h")
        f.addRow("Minimum net ROI", self.min_roi)
        f.addRow("Preferred net ROI", self.pref_roi)
        f.addRow("Minimum sales/day (flips)", self.min_sales)
        f.addRow("Minimum sales/day (crafted output)", self.min_sales_craft)
        f.addRow("Max share of visible supply", self.supply)
        f.addRow("Max expected time to sell", self.max_hold)
        f.addRow("Market data counts as stale after", self.max_age)

        f = group("Professions")
        self.bs, self.mining = int_box(0, 300), int_box(0, 300)
        self.only_known = QCheckBox("Only recommend recipes marked as known")
        f.addRow("Blacksmithing skill", self.bs)
        f.addRow("Mining skill (smelting only)", self.mining)
        f.addRow(self.only_known)
        f.addRow(QLabel("Dark Iron is always excluded."))

        f = group("Strategies")
        self.flips = QCheckBox("Buy low, sell high (flips)")
        self.smelt = QCheckBox("Ore-to-bar smelting")
        self.craft = QCheckBox("Blacksmithing crafting")
        for c in (self.flips, self.smelt, self.craft):
            f.addRow(c)

        f = group("Auction House rules")
        self.cut = pct_box(50, 2)
        self.basis = QComboBox(); self.basis.addItems(["vendor", "listing"])
        self.dep2, self.dep8, self.dep24 = pct_box(1000, 2), pct_box(1000, 2), pct_box(1000, 2)
        self.min_dep = int_box(0, 100_000, " c")
        self.undercut = pct_box(50, 2)
        self.capture = pct_box(100)
        self.spread = pct_box(1000)
        f.addRow("AH cut on sale", self.cut)
        f.addRow("Deposit based on", self.basis)
        f.addRow("Deposit rate, 2 h auction", self.dep2)
        f.addRow("Deposit rate, 8 h auction", self.dep8)
        f.addRow("Deposit rate, 24 h auction", self.dep24)
        f.addRow("Minimum deposit", self.min_dep)
        f.addRow("Undercut when listing", self.undercut)
        f.addRow("Share of daily sales you win", self.capture)
        f.addRow("Reject if 75th pct is above 25th by more than", self.spread)

        f = group("Your Auctionator scans")
        self.use_auc = QCheckBox("Use prices from my own Auctionator scans when they are newer")
        self.wow_folder = QLineEdit()
        self.wow_folder.setPlaceholderText(r"e.g. E:\Games\World of Warcraft\_forever_")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout(); row.addWidget(self.wow_folder, 1); row.addWidget(browse)
        self.auc_realm = QLineEdit()
        f.addRow(self.use_auc)
        f.addRow("WoW Forever folder", row)
        f.addRow("Auctionator realm name", self.auc_realm)
        f.addRow(QLabel("Auctionator saves its data when you /reload, log out or exit. "
                        "The scanner picks it up within 10 seconds."))

        f = group("Scanning")
        self.interval = int_box(15, 24 * 60, " min")
        self.notify = QCheckBox("Show a notification for new opportunities")
        self.auto_update = QCheckBox("Install updates automatically (checked hourly; the app restarts itself)")
        self.key = QLineEdit(); self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("optional free AHledger API key (ahlk_...)")
        f.addRow("Automatic scan every", self.interval)
        f.addRow(self.notify)
        f.addRow(self.auto_update)
        f.addRow("AHledger API key", self.key)
        f.addRow(QLabel("Without a key AHledger allows 30 requests/min from 10 Dec 2026; "
                        "a free key from ahledger.com raises this and makes scans faster."))

        btns = QHBoxLayout()
        save, reset = QPushButton("Save settings"), QPushButton("Restore defaults")
        save.clicked.connect(self.save)
        reset.clicked.connect(lambda: self.load(Settings(known_recipes=self.settings.known_recipes)))
        btns.addStretch(); btns.addWidget(reset); btns.addWidget(save)
        col.addLayout(btns)
        col.addStretch()

        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setWidget(w)
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0); lay.addWidget(scroll)
        self.load(settings)

    def load(self, s: Settings) -> None:
        self.bankroll.setValue(s.bankroll / 10_000)
        self.reserve.setValue(s.cash_reserve / 10_000)
        self.exposure.setValue(s.max_exposure_per_item / 10_000)
        self.min_roi.setValue(s.min_roi_bp / 100)
        self.pref_roi.setValue(s.preferred_roi_bp / 100)
        self.min_sales.setValue(s.min_sales_per_day_flip)
        self.min_sales_craft.setValue(s.min_sales_per_day_craft)
        self.supply.setValue(s.max_supply_share_bp / 100)
        self.max_hold.setValue(int(s.max_hold_hours))
        self.max_age.setValue(s.max_data_age_hours)
        self.bs.setValue(s.blacksmithing_skill)
        self.mining.setValue(s.mining_skill)
        self.only_known.setChecked(s.only_known_recipes)
        self.flips.setChecked(s.enable_flips)
        self.smelt.setChecked(s.enable_smelting)
        self.craft.setChecked(s.enable_crafting)
        self.cut.setValue(s.ah_cut_bp / 100)
        self.basis.setCurrentText(s.deposit_basis)
        self.dep2.setValue(s.deposit_rates_bp.get(2, 0) / 100)
        self.dep8.setValue(s.deposit_rates_bp.get(8, 0) / 100)
        self.dep24.setValue(s.deposit_rates_bp.get(24, 0) / 100)
        self.min_dep.setValue(s.min_deposit)
        self.undercut.setValue(s.undercut_bp / 100)
        self.capture.setValue(s.market_capture_bp / 100)
        self.spread.setValue(s.max_reference_spread_bp / 100)
        self.interval.setValue(s.scan_interval_minutes)
        self.notify.setChecked(s.notify_new_opportunities)
        self.auto_update.setChecked(s.auto_update)
        self.key.setText(s.api_key)
        self.use_auc.setChecked(s.use_auctionator)
        self.wow_folder.setText(s.wow_folder)
        self.auc_realm.setText(s.auctionator_realm)

    def collect(self) -> Settings:
        bp = lambda box: int(round(box.value() * 100))
        return replace(
            self.settings,
            bankroll=gold(self.bankroll.value()), cash_reserve=gold(self.reserve.value()),
            max_exposure_per_item=gold(self.exposure.value()),
            min_roi_bp=bp(self.min_roi), preferred_roi_bp=bp(self.pref_roi),
            min_sales_per_day_flip=self.min_sales.value(), min_sales_per_day_craft=self.min_sales_craft.value(),
            max_supply_share_bp=bp(self.supply), max_hold_hours=float(self.max_hold.value()),
            max_data_age_hours=self.max_age.value(),
            blacksmithing_skill=self.bs.value(), mining_skill=self.mining.value(),
            only_known_recipes=self.only_known.isChecked(),
            enable_flips=self.flips.isChecked(), enable_smelting=self.smelt.isChecked(),
            enable_crafting=self.craft.isChecked(),
            ah_cut_bp=bp(self.cut), deposit_basis=self.basis.currentText(),
            deposit_rates_bp={2: bp(self.dep2), 8: bp(self.dep8), 24: bp(self.dep24)},
            min_deposit=self.min_dep.value(), undercut_bp=bp(self.undercut),
            market_capture_bp=bp(self.capture), max_reference_spread_bp=bp(self.spread),
            scan_interval_minutes=self.interval.value(), notify_new_opportunities=self.notify.isChecked(),
            auto_update=self.auto_update.isChecked(),
            api_key=self.key.text().strip(),
            use_auctionator=self.use_auc.isChecked(), wow_folder=self.wow_folder.text().strip(),
            auctionator_realm=self.auc_realm.text().strip() or "PvP Alliance",
        )

    def _browse(self) -> None:
        from PySide6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(self, "Select the _forever_ folder", self.wow_folder.text())
        if d:
            self.wow_folder.setText(d)

    def save(self) -> None:
        try:
            s = self.collect()
            s.validate()
            if s.market_capture_bp <= 0:
                raise ValueError("share of daily sales you win must be above 0 %")
        except ValueError as e:
            QMessageBox.warning(self, "Invalid settings", str(e))
            return
        self.settings = s
        self.saved.emit(s)
