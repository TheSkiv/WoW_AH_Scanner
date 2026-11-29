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


def _build(data: MarketData, item_id: int, name: str, qty: int, now: datetime, s: Settings) -> Opportunity:
    snap = fresh_snapshot(data, item_id, now, s, name)
    buy = snap.min_buyout
    if buy is None or buy <= 0:
        raise Reject("no current buyout price")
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
    lines = [CalcLine(f"Buy {qty} x {fmt(buy)} (current cheapest listing)", -cost, True)] + sale.lines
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
            f"You can buy {qty} units at or below {fmt(max_buy)} each. The API shows only the cheapest "
            f"listing ({fmt(buy)}); check the AH and stop buying above {fmt(max_buy)}.",
            f"You win {s.market_capture_bp / 100:g} % of the item's daily sales while listed as cheapest.",
            *sale.resale.explanation,
        ],
        risks=risk_notes,
        reasons=[
            f"Cheapest listing {fmt(buy)} vs conservative resale {fmt(sale.resale.price)}.",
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
