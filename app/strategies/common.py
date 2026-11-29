"""Shared sale evaluation: resale price, AH cut, deposits, profit, ROI, risk."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.engine.fees import DepositPlan, ah_cut, plan_deposit
from app.engine.opportunity import CalcLine, Risk
from app.engine.pricing import ResaleEstimate, conservative_resale, data_age_hours, is_fresh
from app.models.market import MarketData, PriceSnapshot
from app.models.money import fmt
from app.models.settings import Settings


class Reject(Exception):
    """Raised inside an evaluation to reject a candidate with a reason."""


@dataclass
class SaleEval:
    units: int
    snapshot: PriceSnapshot
    resale: ResaleEstimate
    deposit: DepositPlan
    hold_hours: float
    gross: int
    cut: int
    net_revenue: int
    lines: list[CalcLine] = field(default_factory=list)


def units_per_hour(sales_per_day: float, settings: Settings) -> float:
    return sales_per_day * settings.market_capture_bp / 10_000 / 24


def fresh_snapshot(data: MarketData, item_id: int, now: datetime, settings: Settings, what: str) -> PriceSnapshot:
    snap = data.prices.get(item_id)
    if snap is None:
        raise Reject(f"no current price for {what}")
    if not is_fresh(snap.observed_at, now, settings):
        age = data_age_hours(snap.observed_at, now)
        raise Reject(f"price data for {what} is stale ({age:.1f} h old)")
    return snap


def evaluate_sale(
    data: MarketData,
    item_id: int,
    units: int,
    *,
    include_current_min: bool,
    now: datetime,
    settings: Settings,
    min_sales_per_day: float,
) -> SaleEval:
    snap = fresh_snapshot(data, item_id, now, settings, "the item to sell")
    spd = snap.sales_per_day
    if spd is None:
        raise Reject("no sales-per-day estimate")
    if spd < min_sales_per_day:
        raise Reject(f"sells {spd:g}/day, below the {min_sales_per_day:g}/day minimum")
    rate = units_per_hour(spd, settings)
    hold = units / rate
    if hold > settings.max_hold_hours:
        raise Reject(f"expected {hold:.0f} h to sell, above the {settings.max_hold_hours:.0f} h limit")

    resale = conservative_resale(snap, data.history.get(item_id), include_current_min=include_current_min,
                                 hold_hours=hold, now=now, settings=settings)
    if not resale.ok:
        label = "unreliable prices" if any(p.startswith("erratic") for p in resale.problems) else "insufficient data"
        raise Reject(f"{label}: " + "; ".join(resale.problems))
    price = resale.price
    dep = plan_deposit(qty=units, units_per_hour=rate, vendor_sell=data.vendor_prices.get(item_id),
                       listing_price=price, settings=settings)
    if dep is None:
        raise Reject("deposit cannot be calculated (vendor price unknown)")
    cut = ah_cut(price, settings) * units
    gross = price * units
    net = gross - cut - dep.expected_loss
    lines = [
        CalcLine(f"Resale {units} x {fmt(price)}", gross, False, "conservative estimate"),
        CalcLine(f"AH cut {settings.ah_cut_bp / 100:g} %", -cut, True),
        CalcLine(f"Deposits lost on expired listings ({dep.duration_hours} h auctions)",
                 -dep.expected_loss, False,
                 f"{fmt(dep.deposit_per_unit)}/unit per listing, ~{dep.expected_relists:.2f} relists/unit"),
    ]
    return SaleEval(units, snap, resale, dep, hold, gross, cut, net, lines)


def roi_bp(net_profit: int, cost: int) -> int:
    if cost <= 0:
        raise Reject("acquisition cost is zero or unknown")
    return net_profit * 10_000 // cost


def max_unit_cost_for_roi(net_revenue: int, units: int, settings: Settings) -> int:
    """Highest acquisition cost per unit that still meets the minimum ROI."""
    if units <= 0 or net_revenue <= 0:
        return 0
    return net_revenue * 10_000 // (units * (10_000 + settings.min_roi_bp))


def best_quantity(try_build, cap: int):
    """Quantity in 1..cap with the highest expected net profit that passes every check.

    1. If a single unit fails, reject with that reason (bigger lots only lengthen
       the hold and add deposit risk).
    2. Binary-search the largest viable quantity (viability is monotone).
    3. Ternary-search net profit on 1..max (profit rises, then falls as deposit
       losses and the trend haircut grow with the lot size)."""
    cache: dict = {}

    def build(q: int):
        if q not in cache:
            try:
                cache[q] = try_build(q)
            except Reject:
                cache[q] = None
        return cache[q]

    first = try_build(1)  # raises Reject with the real reason
    cache[1] = first
    lo, hi = 1, cap
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if build(mid) is not None:
            lo = mid
        else:
            hi = mid - 1

    def profit(q: int) -> int:
        o = build(q)
        return o.net_profit if o is not None else -(10**18)

    a, b = 1, lo
    while b - a > 2:
        m1, m2 = a + (b - a) // 3, b - (b - a) // 3
        if profit(m1) < profit(m2):
            a = m1 + 1
        else:
            b = m2
    best_q = max(range(a, b + 1), key=lambda q: (profit(q), -q))
    return build(best_q)


def rate_risk(sale: SaleEval, roi: int, settings: Settings) -> tuple[Risk, list[str]]:
    notes: list[str] = []
    score = 0
    if sale.hold_hours > 24:
        score += 1
        notes.append(f"Slow exit: about {sale.hold_hours:.0f} h to sell everything.")
    if sale.hold_hours > 48:
        score += 1
    t = sale.resale.trend_per_day
    if t is not None and t < -0.02:
        score += 1
        notes.append(f"Price trend is falling {abs(t):.1%} per day.")
    if sale.resale.spread is not None and sale.resale.spread > 0.25:
        score += 1
        notes.append(f"Wide price spread ({sale.resale.spread:.0%} between 25th and 75th percentile).")
    if roi < settings.preferred_roi_bp:
        score += 1
        notes.append("ROI is below the preferred 25 %, so small price moves can erase the profit.")
    if roi > 15_000:
        score = max(score, 1)
        notes.append(f"ROI of {roi / 100:.0f} % is unusually high: thin market or a mispriced listing. "
                     "Check the item's listings on the AH before committing.")
    if sale.deposit.expected_loss > 0:
        notes.append("Some listings are expected to expire; their deposits are lost.")
    risk = Risk.LOW if score == 0 else Risk.MEDIUM if score <= 2 else Risk.HIGH
    return risk, notes
