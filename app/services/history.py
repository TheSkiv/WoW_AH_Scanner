"""Local history (SQLite): scans, detected opportunities, outcomes, notifications.

Only the scanner's own estimates are stored, plus one later observed price per
opportunity to compare the estimate with what the market actually did. Raw
AHledger price tables are never archived (AHledger terms, from 10 Dec 2026).
No trading results are stored: the app does not trade."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.engine.opportunity import Opportunity
from app.services.scanner import ScanOutcome

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY, started TEXT, finished TEXT, prices_as_of TEXT,
    status TEXT, opportunities INTEGER, rejections INTEGER, requests INTEGER, errors TEXT);
CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY, scan_id INTEGER REFERENCES scans(id) ON DELETE CASCADE,
    key TEXT, kind TEXT, name TEXT, item_id INTEGER, buy_price INTEGER, max_buy_price INTEGER,
    resale_price INTEGER, quantity INTEGER, net_profit INTEGER, roi_bp INTEGER,
    total_investment INTEGER, risk TEXT, sales_per_day REAL, visible_supply INTEGER,
    hold_hours REAL, data_time TEXT);
CREATE INDEX IF NOT EXISTS opp_key ON opportunities(key);
CREATE TABLE IF NOT EXISTS outcomes (
    opp_id INTEGER PRIMARY KEY REFERENCES opportunities(id) ON DELETE CASCADE,
    observed_at TEXT, observed_median INTEGER, observed_cheapest INTEGER);
CREATE TABLE IF NOT EXISTS disappeared (
    id INTEGER PRIMARY KEY, scan_id INTEGER REFERENCES scans(id) ON DELETE CASCADE,
    key TEXT, name TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS notified (key TEXT PRIMARY KEY, buy_price INTEGER, at TEXT);
"""

RETENTION_DAYS = 90
RENOTIFY_CHANGE_BP = 500  # notify again if the buy price moved more than 5 %


@dataclass
class ScanRecord:
    scan_id: int
    new_keys: set[str]
    disappeared: list[tuple[str, str]]


class History:
    def __init__(self, path: Path | str):
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # --- recording ----------------------------------------------------------------
    def record(self, outcome: ScanOutcome) -> ScanRecord:
        res = outcome.result
        status = ("cancelled" if outcome.cancelled else "blocked" if res.blocked_reason else "ok")
        errors = "; ".join(f"{k}: {v}" for k, v in list(outcome.errors.items())[:20])
        if res.blocked_reason:
            errors = (res.blocked_reason + ("; " + errors if errors else ""))
        prev_id, prev = self._last_ok_scan()
        cur = self.db.execute(
            "INSERT INTO scans(started, finished, prices_as_of, status, opportunities, rejections, requests, errors)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (outcome.started.isoformat(), outcome.finished.isoformat(),
             outcome.data.prices_as_of.isoformat() if outcome.data.prices_as_of else None,
             status, len(res.opportunities), len(res.rejections), outcome.requests, errors))
        scan_id = cur.lastrowid
        for o in res.opportunities:
            self._insert_opp(scan_id, o)

        new_keys: set[str] = set()
        disappeared: list[tuple[str, str]] = []
        if status == "ok":
            cur_keys = {o.key for o in res.opportunities}
            new_keys = cur_keys - set(prev)
            for key, name in prev.items():
                if key not in cur_keys:
                    disappeared.append((key, name))
                    self.db.execute("INSERT INTO disappeared(scan_id, key, name, last_seen) VALUES (?,?,?,?)",
                                    (scan_id, key, name, outcome.started.isoformat()))
            self._record_outcomes(outcome)
        self._purge(outcome.started)
        self.db.commit()
        return ScanRecord(scan_id, new_keys, disappeared)

    def _insert_opp(self, scan_id: int, o: Opportunity) -> None:
        self.db.execute(
            "INSERT INTO opportunities(scan_id, key, kind, name, item_id, buy_price, max_buy_price, resale_price,"
            " quantity, net_profit, roi_bp, total_investment, risk, sales_per_day, visible_supply, hold_hours,"
            " data_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (scan_id, o.key, o.kind.value, o.name, o.item_id, o.buy_price, o.max_buy_price, o.resale_price,
             o.quantity, o.net_profit, o.roi_bp, o.total_investment, o.risk.value, o.sales_per_day,
             o.visible_supply, o.hold_hours, o.data_time.isoformat()))

    def _last_ok_scan(self) -> tuple[int | None, dict[str, str]]:
        row = self.db.execute("SELECT id FROM scans WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None, {}
        rows = self.db.execute("SELECT key, name FROM opportunities WHERE scan_id=?", (row[0],)).fetchall()
        return row[0], dict(rows)

    def _record_outcomes(self, outcome: ScanOutcome) -> None:
        """For earlier opportunities whose expected hold has passed, store the price seen now."""
        now = outcome.finished
        rows = self.db.execute(
            "SELECT o.id, o.item_id, o.data_time, o.hold_hours FROM opportunities o"
            " LEFT JOIN outcomes x ON x.opp_id = o.id WHERE x.opp_id IS NULL").fetchall()
        for opp_id, item_id, data_time, hold in rows:
            due = datetime.fromisoformat(data_time) + timedelta(hours=max(1.0, hold or 0))
            if due > now:
                continue
            p = outcome.data.prices.get(item_id)
            if p is None:
                continue
            self.db.execute("INSERT INTO outcomes VALUES (?,?,?,?)",
                            (opp_id, now.isoformat(), p.median, p.min_buyout))

    def _purge(self, now: datetime) -> None:
        cutoff = (now - timedelta(days=RETENTION_DAYS)).isoformat()
        self.db.execute("DELETE FROM scans WHERE started < ?", (cutoff,))

    # --- notifications -----------------------------------------------------------------
    def to_notify(self, opps: list[Opportunity]) -> list[Opportunity]:
        """Opportunities not yet notified, or whose buy price moved > 5 % since."""
        out = []
        for o in opps:
            row = self.db.execute("SELECT buy_price FROM notified WHERE key=?", (o.key,)).fetchone()
            if row and row[0] and abs(o.buy_price - row[0]) * 10_000 <= row[0] * RENOTIFY_CHANGE_BP:
                continue
            out.append(o)
        return out

    def mark_notified(self, opps: list[Opportunity]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for o in opps:
            self.db.execute("INSERT OR REPLACE INTO notified VALUES (?,?,?)", (o.key, o.buy_price, now))
        self.db.commit()

    # --- queries for the UI --------------------------------------------------------------
    def scans(self, limit: int = 200) -> list[tuple]:
        return self.db.execute(
            "SELECT id, started, prices_as_of, status, opportunities, rejections, requests, errors"
            " FROM scans ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def opportunities(self, limit: int = 500) -> list[tuple]:
        """Past opportunities with the later observed price (estimate vs outcome)."""
        return self.db.execute(
            "SELECT s.started, o.kind, o.name, o.buy_price, o.resale_price, o.net_profit, o.roi_bp,"
            " o.quantity, o.risk, x.observed_median, x.observed_cheapest"
            " FROM opportunities o JOIN scans s ON s.id = o.scan_id"
            " LEFT JOIN outcomes x ON x.opp_id = o.id ORDER BY o.id DESC LIMIT ?", (limit,)).fetchall()

    def disappeared_list(self, limit: int = 200) -> list[tuple]:
        return self.db.execute("SELECT last_seen, key, name FROM disappeared ORDER BY id DESC LIMIT ?",
                               (limit,)).fetchall()

    def last_success(self) -> tuple[str, str] | None:
        return self.db.execute("SELECT finished, prices_as_of FROM scans WHERE status='ok'"
                               " ORDER BY id DESC LIMIT 1").fetchone()
