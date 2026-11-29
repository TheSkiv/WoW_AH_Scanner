"""CI helper: seed user data like an older version left it, then verify it survived
an update. Usage: python tools/ci_data.py seed|check <data root>"""

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.history import MIGRATIONS, SCHEMA_VERSION  # noqa: E402

MARK_BANKROLL = 1_230_000


def seed(root: Path) -> None:
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "data" / "history").mkdir(parents=True, exist_ok=True)
    (root / "config" / "settings.json").write_text(json.dumps(
        {"bankroll": MARK_BANKROLL, "known_recipes": [3307], "auto_update": False}))
    db = sqlite3.connect(str(root / "data" / "history" / "history.db"))
    db.executescript(MIGRATIONS[0])          # schema of v1.0-v1.2, user_version 0
    db.execute("INSERT INTO scans(started, status, opportunities) VALUES ('2025-01-01T00:00:00+00:00','ok',7)")
    db.commit()
    db.close()
    print("seeded", root)


def check(root: Path) -> None:
    s = json.loads((root / "config" / "settings.json").read_text())
    assert s["bankroll"] == MARK_BANKROLL, f"settings lost: {s.get('bankroll')}"
    assert s["known_recipes"] == [3307], "known recipes lost"
    db = sqlite3.connect(str(root / "data" / "history" / "history.db"))
    started, n = db.execute("SELECT started, opportunities FROM scans ORDER BY id LIMIT 1").fetchone()
    assert (started[:10], n) == ("2025-01-01", 7), "old scan lost"
    v = db.execute("PRAGMA user_version").fetchone()[0]
    assert v == SCHEMA_VERSION, f"database not migrated (version {v})"
    print(f"data intact after update; database migrated to version {v}")


if __name__ == "__main__":
    {"seed": seed, "check": check}[sys.argv[1]](Path(sys.argv[2]))
