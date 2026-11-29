"""Qt table models."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor

from app.engine.opportunity import Opportunity, Risk
from app.models.money import fmt

SORT_ROLE = Qt.UserRole + 1
RISK_COLORS = {Risk.LOW: "#2e7d32", Risk.MEDIUM: "#b26a00", Risk.HIGH: "#c62828"}


def local_time(dt: datetime | None) -> str:
    return dt.astimezone().strftime("%d %b %H:%M") if dt else "n/a"


def hours_text(h: float) -> str:
    return f"{h:.0f} h" if h >= 1 else f"{h * 60:.0f} min"


class OpportunityModel(QAbstractTableModel):
    COLUMNS = [
        ("Type", lambda o: o.kind.value, lambda o: o.kind.value),
        ("Item", lambda o: o.name, lambda o: o.name.lower()),
        ("Buy price", lambda o: fmt(o.buy_price), lambda o: o.buy_price),
        ("Max buy", lambda o: fmt(o.max_buy_price), lambda o: o.max_buy_price or 0),
        ("Conservative resale", lambda o: fmt(o.resale_price), lambda o: o.resale_price),
        ("Net profit", lambda o: fmt(o.net_profit), lambda o: o.net_profit),
        ("Net ROI", lambda o: f"{o.roi:.1%}", lambda o: o.roi_bp),
        ("Sales/day", lambda o: f"{o.sales_per_day:,.0f}" if o.sales_per_day >= 10 else f"{o.sales_per_day:.1f}",
         lambda o: o.sales_per_day),
        ("Visible supply", lambda o: f"{o.visible_supply:,}", lambda o: o.visible_supply),
        ("Rec. qty", lambda o: str(o.quantity), lambda o: o.quantity),
        ("Total investment", lambda o: fmt(o.total_investment), lambda o: o.total_investment),
        ("Holding period", lambda o: hours_text(o.hold_hours), lambda o: o.hold_hours),
        ("Risk", lambda o: o.risk.value, lambda o: list(Risk).index(o.risk)),
        ("Data time", lambda o: local_time(o.data_time), lambda o: o.data_time.timestamp()),
    ]

    def __init__(self):
        super().__init__()
        self.rows: list[Opportunity] = []

    def set_rows(self, rows: list[Opportunity]) -> None:
        self.beginResetModel()
        self.rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.COLUMNS[section][0]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        o = self.rows[index.row()]
        _, show, key = self.COLUMNS[index.column()]
        if role == Qt.DisplayRole:
            return show(o)
        if role == SORT_ROLE:
            return key(o)
        if role == Qt.ForegroundRole and self.COLUMNS[index.column()][0] == "Risk":
            return QColor(RISK_COLORS[o.risk])
        if role == Qt.TextAlignmentRole and index.column() >= 2:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.UserRole:
            return o
        return None


class KindFilterProxy(QSortFilterProxyModel):
    def __init__(self):
        super().__init__()
        self.kind: str | None = None
        self.setSortRole(SORT_ROLE)

    def set_kind(self, kind: str | None) -> None:
        if hasattr(self, "beginFilterChange"):  # Qt >= 6.10
            self.beginFilterChange()
            self.kind = kind
            self.endFilterChange()
        else:
            self.kind = kind
            self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        if not self.kind:
            return True
        return self.sourceModel().rows[row].kind.value == self.kind


class ListModel(QAbstractTableModel):
    """Generic read-only table of tuples."""

    def __init__(self, headers: list[str]):
        super().__init__()
        self.headers = headers
        self.rows: list[tuple] = []

    def set_rows(self, rows) -> None:
        self.beginResetModel()
        self.rows = [tuple(r) for r in rows]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        v = self.rows[index.row()][index.column()]
        if role in (Qt.DisplayRole, SORT_ROLE):
            if role == Qt.DisplayRole and v is None:
                return "n/a"
            return v if role == SORT_ROLE else str(v)
        return None
