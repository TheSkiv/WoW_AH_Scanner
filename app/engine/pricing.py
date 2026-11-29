"""Conservative resale price.

reference = lowest of the available, relevant prices:
  * 7-day median
  * median of the hourly 25th-percentile prices over the last 24 h
  * current scan median
  * current cheapest listing (only when that listing will still be there when we
    sell, i.e. for crafted/smelted output, not for a flip where we buy it)

price = reference x (1 - undercut)            # we must list below the competition
price = price x (1 + trend_per_day x hold_days)  # only when the trend is falling,
                                               # floored at 50 % of the reference

Requires the 7-day median and at least 3 hourly points in the last 24 h; otherwise
the estimate is "insufficient data" and no opportunity is produced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from app.models.market import PriceHistory, PriceSnapshot
from app.models.money import fmt, pct_of
from app.models.settings import Settings

MIN_POINTS_24H = 3
MIN_DAYS_TREND = 3


@dataclass
class ResaleEstimate:
    price: int | None
    reference: int | None = None
    components: dict[str, int] = field(default_factory=dict)
    trend_per_day: float | None = None   # fractional change per day (e.g. -0.05)
    spread: float | None = None          # p75/p25 - 1 over 24 h
    problems: list[str] = field(default_factory=list)
    explanation: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.price is not None and not self.problems


def daily_trend(history: PriceHistory, now: datetime) -> float | None:
    """Least-squares slope of daily median prices over the last 7 days,
    as a fraction of the mean price per day. None with < 3 days of data."""
    cutoff = now - timedelta(days=7)
    by_day: dict[str, list[int]] = {}
    for p in history.series:
        if p.t >= cutoff and p.median is not None:
            by_day.setdefault(p.t.date().isoformat(), []).append(p.median)
    if len(by_day) < MIN_DAYS_TREND:
        return None
    days = sorted(by_day)
    xs = list(range(len(days)))
    ys = [median(by_day[d]) for d in days]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0 or my <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    return slope / my


def conservative_resale(
    snapshot: PriceSnapshot,
    history: PriceHistory | None,
    *,
    include_current_min: bool,
    hold_hours: float,
    now: datetime,
    settings: Settings,
) -> ResaleEstimate:
    est = ResaleEstimate(price=None)
    m7 = snapshot.median_7d if snapshot.median_7d is not None else (history.median_7d if history else None)
    if m7 is None:
        est.problems.append("no 7-day median")
    else:
        est.components["7-day median"] = m7

    if history is None:
        est.problems.append("no price history")
    else:
        recent = [p for p in history.series if p.t >= now - timedelta(hours=24)]
        p25s = [p.p25 for p in recent if p.p25 is not None]
        p75s = [p.p75 for p in recent if p.p75 is not None]
        if len(p25s) < MIN_POINTS_24H:
            est.problems.append("fewer than 3 hourly price points in the last 24 h")
        else:
            p25 = int(median(p25s))
            est.components["24 h 25th percentile"] = p25
            if p75s and p25 > 0:
                est.spread = median(p75s) / p25 - 1
                if est.spread * 10_000 > settings.max_reference_spread_bp:
                    est.problems.append(f"erratic prices: 75th percentile is {est.spread:.0%} above 25th")
        est.trend_per_day = daily_trend(history, now)

    if snapshot.median is not None:
        est.components["current median"] = snapshot.median
    if include_current_min:
        if snapshot.min_buyout is None:
            est.problems.append("no current cheapest listing")
        else:
            est.components["current cheapest listing"] = snapshot.min_buyout

    if est.problems:
        return est

    est.reference = min(est.components.values())
    ref_name = min(est.components, key=est.components.get)
    price = est.reference - pct_of(est.reference, settings.undercut_bp, round_up=True)
    est.explanation.append(
        "Reference = lowest of " + ", ".join(f"{k} {fmt(v)}" for k, v in est.components.items())
        + f" -> {ref_name} {fmt(est.reference)}."
    )
    est.explanation.append(f"Undercut {settings.undercut_bp / 100:g} %: {fmt(price)}.")

    if est.trend_per_day is not None and est.trend_per_day < 0:
        factor = max(0.5, 1 + est.trend_per_day * hold_hours / 24)
        adjusted = int(price * factor)
        est.explanation.append(
            f"Prices falling {abs(est.trend_per_day):.1%}/day; over the expected "
            f"{hold_hours:.0f} h hold: x{factor:.3f} -> {fmt(adjusted)}."
        )
        price = adjusted
    est.price = max(price, 0)
    return est


def data_age_hours(observed_at: datetime | None, now: datetime) -> float | None:
    if observed_at is None:
        return None
    return (now - observed_at).total_seconds() / 3600


def is_fresh(observed_at: datetime | None, now: datetime, settings: Settings) -> bool:
    age = data_age_hours(observed_at, now)
    return age is not None and age <= settings.max_data_age_hours
