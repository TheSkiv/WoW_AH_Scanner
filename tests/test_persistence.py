"""Data must survive updates and be kept indefinitely."""

import json
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from app.models.settings import Settings
from app.services.auctionator import AuctionatorData, AuctionatorItem, Posting
from app.services.history import MIGRATIONS, SCHEMA_VERSION, History
from tests.test_services import FakeClient
from app.services.scanner import ItemInfoCache, Scanner
from tests.factories import NOW


def v1_database(path):
    """A history.db exactly as v1.0.0-v1.2.0 created it (no user_version)."""
    db = sqlite3.connect(str(path))
    db.executescript(MIGRATIONS[0])
    db.execute("INSERT INTO scans(started, status, opportunities) VALUES ('2026-11-29T10:00:00+00:00', 'ok', 3)")
    db.execute("INSERT INTO notified VALUES ('flip:1', 100, '2026-11-29')")
    db.commit()
    db.close()


def test_old_database_is_upgraded_without_losing_data(tmp_path):
    p = tmp_path / "history.db"
    v1_database(p)
    h = History(p)
    assert h.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert h.scans()[0][4] == 3                       # old scan still there
    assert h.db.execute("SELECT COUNT(*) FROM notified").fetchone()[0] == 1
    assert h.archive_summary()["price_rows"] == 0     # new tables exist
    h.close()
    assert History(p).migrate() == SCHEMA_VERSION     # re-opening is a no-op


def test_newer_database_is_left_alone(tmp_path):
    p = tmp_path / "history.db"
    History(p).close()
    db = sqlite3.connect(str(p))
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
    db.commit()
    db.close()
    assert History(p).migrate() == SCHEMA_VERSION + 5  # downgrade: no changes, still opens


def test_scans_are_never_purged(tmp_path):
    h = History(tmp_path / "h.db")
    out = Scanner(FakeClient(), Settings(), ItemInfoCache(tmp_path / "i.json")).scan(now=lambda: NOW)
    old = replace(out, started=NOW - timedelta(days=400), finished=NOW - timedelta(days=400))
    h.record(old)
    h.record(out)
    assert len(h.scans()) == 2                        # a 400-day-old scan is kept


def auc_with(days: dict, postings=()):
    item = AuctionatorItem("100", 100, 1, 1, max(days), NOW,
                           daily_low={d: v[0] for d, v in days.items()},
                           daily_high={d: v[1] for d, v in days.items()},
                           daily_qty={d: v[2] for d, v in days.items()})
    return AuctionatorData(path=None, file_time=NOW, full_scan_time=NOW, realm="PvP Alliance",
                           items={100: item}, postings=list(postings))


def test_archive_keeps_days_auctionator_forgets(tmp_path):
    h = History(tmp_path / "h.db")
    d1, d2, d3 = date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)
    post = Posting("100", 100, 500, 2, datetime(2026, 11, 2, tzinfo=timezone.utc))
    h.archive_auctionator(auc_with({d1: (90, 120, 5), d2: (100, 110, 7)}, [post]))
    # later file: Auctionator pruned day 1, day 2 got a lower low, day 3 is new
    rows, new_posts = h.archive_auctionator(auc_with({d2: (95, 105, 3), d3: (80, 85, 9)}, [post]))
    assert new_posts == 0                              # same posting not duplicated
    assert h.price_series(100) == [
        ("2026-11-01", 90, 120, 5),                    # kept after Auctionator dropped it
        ("2026-11-02", 95, 110, 7),                    # lowest low, highest high, max quantity
        ("2026-11-03", 80, 85, 9),
    ]
    assert h.archive_summary()["postings"] == 1


def test_backup_is_a_complete_copy(tmp_path):
    h = History(tmp_path / "h.db")
    h.archive_auctionator(auc_with({date(2026, 11, 1): (1, 2, 3)}))
    b = h.backup(tmp_path / "backups", "before-1.3.0")
    copy = History(b)
    assert copy.price_series(100) == h.price_series(100)
    copy.close()
    for i in range(12):
        h.backup(tmp_path / "backups", f"t{i:02d}")
    assert len(list((tmp_path / "backups").glob("history-*.db"))) == 10  # bounded


def test_settings_from_older_and_newer_versions(tmp_path):
    p = tmp_path / "settings.json"
    old = json.loads(Settings(bankroll=1_230_000, known_recipes=[3307]).to_json())
    del old["auto_update"]                            # field that didn't exist yet
    old["some_future_option"] = 42                    # field from a newer version
    old["min_roi_bp"] = "not a number"                # corrupted value
    p.write_text(json.dumps(old))
    s = Settings.load(p)
    assert s.bankroll == 1_230_000 and s.known_recipes == [3307]   # user values kept
    assert s.auto_update is True and s.min_roi_bp == 1500          # defaults filled in
