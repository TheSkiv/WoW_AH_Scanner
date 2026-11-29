"""Strategy A: buy listings below a conservative resale price and relist them."""

from __future__ import annotations

from datetime import datetime

from app.engine.fees import deposit_per_unit
from app.engine.opportunity import CalcLine, Kind, Opportunity, Rejection
from app.engine.sizing import Candidate, exposure_cap, supply_cap
from app.models.market import MarketData
from app.models.money import fmt
from app.models.settings import Settings
from app.strategies.common import (
    Reject,
    best_quantity,
    evaluate_sale,
    fresh_snapshot,
    max_unit_cost_for_roi,
    rate_risk,
    roi_bp,
)


def depth_prices(cheapest: int, p25: int, qty: int, supply: int) -> tuple[int, int]:
    """(average, last-unit) price for buying `qty` of `supply` listed units.

    Only the cheapest listing and the 25th-percentile listing price are known, so
    prices are assumed to rise linearly from the cheapest (0 % of supply) to the
    25th percentile (25 % of supply). Buying fraction f costs on average
    cheapest + (p25 - cheapest) x 2f, and the last unit cheapest + (p25 - cheapest) x 4f."""
    gap = max(0, p25 - cheapest)
    if qty <= 1 or gap == 0 or supply <= 0:
        return cheapest, cheapest + (gap * 4 * qty // supply if supply > 0 and qty > 1 else 0)
    avg = cheapest + -(-gap * 2 * qty // supply)        # rounded up
    last = cheapest + -(-gap * 4 * qty // supply)
    return avg, last


def recent_p25(data: MarketData, item_id: int, fallback: int | None) -> int | None:
    h = data.history.get(item_id)
    if h and h.series and h.series[-1].p25 is not None:
        return h.series[-1].p25
    return fallback


def _build(data: MarketData, item_id: int, name: str, qty: int, now: datetime, s: Settings) -> Opportunity:
    snap = fresh_snapshot(data, item_id, now, s, name)
    cheapest = snap.min_buyout
    if cheapest is None or cheapest <= 0:
        raise Reject("no current buyout price")
    p25 = recent_p25(data, item_id, snap.median) or cheapest
    buy, last_unit = depth_prices(cheapest, p25, qty, snap.quantity or 0)
    sale = evaluate_sale(data, item_id, qty, include_current_min=False, now=now, settings=s,
                         min_sales_per_day=s.min_sales_per_day_flip)
    cost = buy * qty
    profit = sale.net_revenue - cost
    roi = roi_bp(profit, cost)
    if roi < s.min_roi_bp:
        raise Reject(f"net ROI {roi / 100:.1f} % is below the {s.min_roi_bp / 100:g} % minimum")
    invest = cost + sale.deposit.upfront
    if invest > s.max_exposure_per_item:
        raise Reject("exceeds the per-item exposure limit")
    if qty > supply_cap(snap.quantity, s):
        raise Reject("more than the allowed share of visible supply")
    risk, risk_notes = rate_risk(sale, roi, s)
    max_buy = max_unit_cost_for_roi(sale.net_revenue, qty, s)
    if qty == 1 or buy == cheapest:
        buy_line = CalcLine(f"Buy {qty} x {fmt(buy)} (current cheapest listing)", -cost, qty == 1)
    else:
        buy_line = CalcLine(f"Buy {qty} at about {fmt(buy)} average", -cost, False,
                            f"cheapest {fmt(cheapest)}, last unit about {fmt(last_unit)}")
    lines = [buy_line] + sale.lines
    lines.append(CalcLine("Net profit", profit, False))
    lines.append(CalcLine(f"Deposit paid up front, refunded on sale ({sale.deposit.duration_hours} h)",
                          sale.deposit.upfront, True, "cash needed, not a cost"))
    return Opportunity(
        kind=Kind.FLIP, key=f"flip:{item_id}", name=name, item_id=item_id,
        buy_price=buy, max_buy_price=max_buy, resale_price=sale.resale.price, quantity=qty,
        output_units=qty, total_investment=invest, net_profit=profit, roi_bp=roi,
        sales_per_day=snap.sales_per_day or 0.0, visible_supply=snap.quantity or 0,
        hold_hours=sale.hold_hours, risk=risk, data_time=snap.observed_at, lines=lines,
        assumptions=[
            f"Only the cheapest listing ({fmt(cheapest)}) and the 25th-percentile listing price ({fmt(p25)}) "
            f"are known. Buying {qty} of {snap.quantity} listed is assumed to cost {fmt(buy)} on average. "
            f"Check the AH and stop buying above {fmt(max_buy)} per unit.",
            f"You win {s.market_capture_bp / 100:g} % of the item's daily sales while listed as cheapest.",
            *sale.resale.explanation,
        ],
        risks=risk_notes,
        reasons=[
            f"Cheapest listing {fmt(cheapest)} vs conservative resale {fmt(sale.resale.price)}.",
            f"Cheapest price and quantity from {data.price_source.get(item_id, 'AHledger')} "
            f"({snap.observed_at.astimezone():%d %b %H:%M}).",
            f"Sells about {snap.sales_per_day:g} units/day; {snap.quantity} listed.",
        ],
    )


def flip_candidates(data: MarketData, now: datetime, s: Settings) -> tuple[list[Candidate], list[Rejection]]:
    cands: list[Candidate] = []
    rejected: list[Rejection] = []
    seen: set[int] = set()
    for deal in data.deals:
        if deal.item_id in seen:
            continue
        seen.add(deal.item_id)
        name = deal.name or data.names.get(deal.item_id, str(deal.item_id))
        key = f"flip:{deal.item_id}"
        if any(k.lower() in name.lower() for k in s.excluded_keywords):
            rejected.append(Rejection(Kind.FLIP, key, name, "excluded by keyword"))
            continue
        try:
            snap = fresh_snapshot(data, deal.item_id, now, s, name)
            if snap.min_buyout is None:
                raise Reject("no current buyout price")
            # Cheapest duration's deposit gives an upper bound on quantity; _build checks exactly.
            dep = deposit_per_unit(duration_hours=min(s.deposit_rates_bp, key=s.deposit_rates_bp.get), listing_price=snap.median or snap.min_buyout,
                                   vendor_sell=data.vendor_prices.get(deal.item_id), settings=s)
            if dep is None:
                raise Reject("deposit cannot be calculated (vendor price unknown)")
            cap = min(supply_cap(snap.quantity, s), exposure_cap(snap.min_buyout + dep, s))
            if cap < 1:
                raise Reject("quantity limits allow 0 units (supply share or exposure)")
            best = best_quantity(lambda q: _build(data, deal.item_id, name, q, now, s), cap)

            def build(q: int, _id=deal.item_id, _n=name) -> Opportunity | None:
                try:
                    return _build(data, _id, _n, q, now, s)
                except Reject:
                    return None

            cands.append(Candidate(best, build))
        except Reject as e:
            rejected.append(Rejection(Kind.FLIP, key, name, str(e)))
    return cands, rejected
