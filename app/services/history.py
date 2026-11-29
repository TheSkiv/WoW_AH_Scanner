"""Local history (SQLite), kept indefinitely: scans, detected opportunities,
outcomes, notifications, and a permanent archive of the player's own Auctionator
prices and postings.

Raw AHledger price tables are not archived (AHledger's terms from 10 Dec 2026
allow keeping their answers only for their cache lifetime); the scanner's own
estimates and the player's own scans are. No trading results are stored: the app
does not trade.

The database lives in the user's data folder, outside the program folder, so
installs and updates never touch it. Its schema is versioned (PRAGMA user_version)
and upgraded in place by additive migrations; a copy is saved before every update."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone  # noqa: F401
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

# Additive migrations, applied in order. Never edit or remove an entry once released:
# append a new one. Version N = len(MIGRATIONS[:N]).
MIGRATIONS: list[str] = [
    SCHEMA,  # 1: scans, opportunities, outcomes, disappeared, notified (v1.0.0)
    """
    CREATE TABLE IF NOT EXISTS price_archive (
        day TEXT NOT NULL, item_id INTEGER NOT NULL, low INTEGER, high INTEGER, quantity INTEGER,
        source TEXT NOT NULL DEFAULT 'Auctionator', PRIMARY KEY (day, item_id, source));
    CREATE INDEX IF NOT EXISTS price_archive_item ON price_archive(item_id, day);
    CREATE TABLE IF NOT EXISTS posting_archive (
        key TEXT NOT NULL, item_id INTEGER, time TEXT NOT NULL, price INTEGER NOT NULL,
        quantity INTEGER NOT NULL, UNIQUE (key, time, price, quantity));
    CREATE TABLE IF NOT EXISTS item_names (item_id INTEGER PRIMARY KEY, name TEXT);
    """,  # 2: permanent own-price and posting archive (v1.3.0)
]
SCHEMA_VERSION = len(MIGRATIONS)
BACKUPS_KEPT = 10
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
        self.path = path
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.migrate()

    def migrate(self) -> int:
        """Bring the schema up to date. Data is never dropped. A database written by
        a newer version is left as it is (all migrations are additive)."""
        current = self.db.execute("PRAGMA user_version").fetchone()[0]
        for version in range(current, SCHEMA_VERSION):
            self.db.executescript(MIGRATIONS[version])
            self.db.execute(f"PRAGMA user_version = {version + 1}")
            self.db.commit()
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def backup(self, folder: Path, label: str) -> Path:
        """Consistent copy of the whole database (SQLite online backup)."""
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = folder / f"history-{stamp}-{label}.db"
        dest = sqlite3.connect(str(target))
        with dest:
            self.db.backup(dest)
        dest.close()
        old = sorted(folder.glob("history-*.db"))
        for f in old[:-BACKUPS_KEPT]:
            try:
                f.unlink(missing_ok=True)
            except OSError:  # e.g. open in another program on Windows: keep it, try next time
                pass
        return target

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

    # --- permanent archive of the player's own data ---------------------------------
    def archive_auctionator(self, auc) -> tuple[int, int]:
        """Merge every day Auctionator still holds into the permanent archive.

        Auctionator itself forgets old days; the archive keeps them. Re-reading the
        same file is harmless: per item and day the lowest low, highest high and
        largest quantity are kept. Returns (price rows written, new postings)."""
        rows = []
        for it in auc.items.values():
            for day, low in it.daily_low.items():
                rows.append((day.isoformat(), it.item_id, low, it.daily_high.get(day, low), it.daily_qty.get(day)))
        self.db.executemany(
            "INSERT INTO price_archive(day, item_id, low, high, quantity, source) VALUES (?,?,?,?,?,'Auctionator')"
            " ON CONFLICT(day, item_id, source) DO UPDATE SET"
            " low = MIN(COALESCE(low, excluded.low), COALESCE(excluded.low, low)),"
            " high = MAX(COALESCE(high, excluded.high), COALESCE(excluded.high, high)),"
            " quantity = MAX(COALESCE(quantity, 0), COALESCE(excluded.quantity, 0))", rows)
        before = self.db.total_changes
        self.db.executemany(
            "INSERT OR IGNORE INTO posting_archive(key, item_id, time, price, quantity) VALUES (?,?,?,?,?)",
            [(p.key, p.item_id, p.time.isoformat(), p.price, p.quantity) for p in auc.postings])
        new_postings = self.db.total_changes - before
        self.db.commit()
        return len(rows), new_postings

    def remember_names(self, names: dict[int, str]) -> None:
        self.db.executemany("INSERT OR REPLACE INTO item_names VALUES (?,?)",
                            [(k, v) for k, v in names.items() if v])
        self.db.commit()

    def price_series(self, item_id: int) -> list[tuple[str, int, int, int]]:
        """(day, low, high, quantity) from the permanent archive, oldest first."""
        return self.db.execute("SELECT day, low, high, quantity FROM price_archive"
                               " WHERE item_id=? ORDER BY day", (item_id,)).fetchall()

    def archived_postings(self, limit: int = 5000) -> list[tuple]:
        return self.db.execute(
            "SELECT p.time, COALESCE(n.name, p.key), p.quantity, p.price FROM posting_archive p"
            " LEFT JOIN item_names n ON n.item_id = p.item_id ORDER BY p.time DESC LIMIT ?", (limit,)).fetchall()

    def archive_summary(self) -> dict:
        r = self.db.execute("SELECT COUNT(*), COUNT(DISTINCT item_id), MIN(day), MAX(day) FROM price_archive").fetchone()
        s = self.db.execute("SELECT COUNT(*), MIN(started) FROM scans").fetchone()
        p = self.db.execute("SELECT COUNT(*) FROM posting_archive").fetchone()
        return {"price_rows": r[0], "items": r[1], "first_day": r[2], "last_day": r[3],
                "scans": s[0], "first_scan": s[1], "postings": p[0]}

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
