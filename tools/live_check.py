"""Run one real scan against the live AHledger API and write a plain-text report.

Usage:  python tools/live_check.py [report.txt]
Used by the CI build to validate parsers and strategies on real market data."""

from __future__ import annotations

import collections
import logging
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.engine.pricing import data_age_hours  # noqa: E402
from app.models.money import fmt  # noqa: E402
from app.models.settings import Settings  # noqa: E402
from app.services.client import AhLedgerClient  # noqa: E402
from app.services.scanner import ItemInfoCache, Scanner  # noqa: E402


def main() -> int:
    out_path = Path(sys.argv[1] if len(sys.argv) > 1 else "live_report.txt")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    s = Settings()
    client = AhLedgerClient()
    cache = ItemInfoCache(Path(tempfile.mkdtemp()) / "items.json")
    t0 = time.time()
    outcome = Scanner(client, s, cache).scan(lambda m, d, t: logging.info("%s", m) if d in (0, t) or d % 10 == 0 else None)
    now = datetime.now(timezone.utc)
    d, r = outcome.data, outcome.result
    lines = [
        f"Live scan {now:%Y-%m-%d %H:%M} UTC, {outcome.requests} requests, {time.time() - t0:.0f}s",
        f"Price table rows: {len(d.prices)}; prices as of {d.prices_as_of} "
        f"(age {data_age_hours(d.prices_as_of, now) or 0:.2f} h)",
        f"Deals candidates after prefilter: {len(d.deals)}; signals: {len(d.signals)}",
        "Recipes: " + ", ".join(f"{k} {len(v)}" for k, v in d.recipes.items()),
        f"Histories fetched: {len(d.history)}; vendor prices known: {len(d.vendor_prices)}",
        f"Errors: {dict(list(outcome.errors.items())[:15])}",
        f"Blocked: {r.blocked_reason}",
        "",
        f"OPPORTUNITIES ({len(r.opportunities)}), allocated "
        f"{fmt(sum(o.total_investment for o in r.opportunities))} of {fmt(s.available_capital)}:",
    ]
    for o in r.opportunities + r.unallocated:
        tag = "" if o in r.opportunities else "  [not funded]"
        lines.append(f"- {o.kind.value:9} {o.name[:34]:34} qty {o.quantity:4} buy {fmt(o.buy_price):>12} "
                     f"max {fmt(o.max_buy_price):>12} resale {fmt(o.resale_price):>12} profit {fmt(o.net_profit):>11} "
                     f"ROI {o.roi:6.1%} spd {o.sales_per_day:8.1f} hold {o.hold_hours:5.1f}h {o.risk.value}{tag}")
        for line in o.lines:
            lines.append(f"      {line.label}: {fmt(line.copper)}{'' if line.guaranteed else ' (est)'}")
    reasons = collections.Counter()
    for rej in r.rejections:
        key = rej.reason.split(":")[0] if rej.reason.startswith(("insufficient", "excluded")) else rej.reason
        key = key if len(key) < 70 else key[:70] + "…"
        reasons[(rej.kind.value, key.split(" (")[0] if "needs" in key else key)] += 1
    lines += ["", f"REJECTIONS ({len(r.rejections)}), most common:"]
    for (kind, why), n in reasons.most_common(40):
        lines.append(f"  {n:4} {kind:9} {why}")
    lines += ["", "Sample rejected flips:"]
    lines += [f"  {x.name[:40]:40} {x.reason}" for x in r.rejections if x.kind.value == "Flip"][:25]
    lines += ["", "Sample rejected eligible recipes:"]
    lines += [f"  {x.name[:40]:40} {x.reason}" for x in r.rejections
              if x.kind.value != "Flip" and not x.reason.startswith(("needs", "not a smelting", "excluded"))][:40]
    text = "\n".join(lines)
    out_path.write_text(text, encoding="utf-8")
    print(text)
    return 0 if d.prices else 1


if __name__ == "__main__":
    sys.exit(main())
