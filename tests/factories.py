"""Builders for synthetic market data used in tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models.market import (
    Deal,
    MarketData,
    PriceHistory,
    PriceSnapshot,
    Reagent,
    Recipe,
    SeriesPoint,
)

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def snapshot(item_id, *, median, min_buyout=None, qty=100, m7=None, spd=100.0, age_h=0.5):
    return PriceSnapshot(
        item_id=item_id, median=median, min_buyout=min_buyout if min_buyout is not None else median,
        quantity=qty, median_7d=m7 if m7 is not None else median, median_30d=None, low_30d=None,
        high_30d=None, sales_per_day=spd, observed_at=NOW - timedelta(hours=age_h),
    )


def history(item_id, *, median, p25=None, p75=None, hours=48, daily_change=0.0):
    """Hourly series ending now. daily_change: fractional change per day (e.g. -0.05)."""
    pts = []
    for h in range(hours, 0, -1):
        f = 1 + daily_change * (-(h / 24))
        pts.append(SeriesPoint(
            t=NOW - timedelta(hours=h), min=int(median * f * 0.95), median=int(median * f),
            p25=int((p25 if p25 is not None else median) * f),
            p75=int((p75 if p75 is not None else median) * f), quantity=100,
        ))
    return PriceHistory(item_id, f"item{item_id}", NOW, None, median, 100, None, 100.0, tuple(pts))


def market(prices=(), histories=(), vendor=None, deals=(), recipes=None, as_of_age_h=0.5):
    d = MarketData(fetched_at=NOW, prices_as_of=NOW - timedelta(hours=as_of_age_h))
    for s in prices:
        d.prices[s.item_id] = s
    for h in histories:
        d.history[h.item_id] = h
    d.vendor_prices = dict(vendor or {})
    d.deals = list(deals)
    d.recipes = recipes or {}
    return d


def deal(item_id, name="Test Item"):
    return Deal(item_id, name, 1, 1, 1, 1, 1.0, NOW)


def recipe(spell_id, name, prof, skill, result_id, reagents, qty=1, result_name=None):
    return Recipe(spell_id, name, prof, skill, "trainer", result_id, result_name or name,
                  qty, qty, tuple(Reagent(i, n, q) for i, n, q in reagents))
