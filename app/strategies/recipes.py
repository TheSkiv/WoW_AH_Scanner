"""Strategies B and C: smelting (Mining) and Blacksmithing.

Reagents are costed at the current scan *median*, not the cheapest listing,
because buying several units walks up past the cheapest auction. Output is
counted at the recipe's minimum yield."""

from __future__ import annotations

from datetime import datetime

from app.engine.fees import deposit_per_unit
from app.engine.opportunity import CalcLine, Kind, Opportunity, ReagentLine, Rejection
from app.engine.sizing import Candidate, exposure_cap, supply_cap
from app.models.market import MarketData, Recipe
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


def kind_for(recipe: Recipe) -> Kind:
    return Kind.SMELTING if recipe.profession.lower() == "mining" else Kind.CRAFTING


def eligibility(recipe: Recipe, s: Settings) -> str | None:
    """Reason the recipe is not eligible, or None."""
    names = [recipe.name, recipe.result_name, *(r.name for r in recipe.reagents)]
    for kw in s.excluded_keywords:
        if any(kw.lower() in n.lower() for n in names):
            return f"excluded: involves {kw}"
    prof = recipe.profession.lower()
    if prof == "mining":
        if s.smelting_only and not recipe.name.lower().startswith("smelt "):
            return "not a smelting recipe"
        if recipe.skill_required > s.mining_skill:
            return f"needs Mining {recipe.skill_required} (you have {s.mining_skill})"
    elif prof == "blacksmithing":
        if recipe.skill_required > s.blacksmithing_skill:
            return f"needs Blacksmithing {recipe.skill_required} (you have {s.blacksmithing_skill})"
    else:
        return f"profession {recipe.profession} not supported"
    if s.only_known_recipes and recipe.spell_id not in s.known_recipes:
        return "recipe not marked as known"
    return None


def _build(data: MarketData, r: Recipe, crafts: int, now: datetime, s: Settings) -> Opportunity:
    kind = kind_for(r)
    reagent_lines: list[ReagentLine] = []
    cost = 0
    for g in r.reagents:
        snap = fresh_snapshot(data, g.item_id, now, s, f"reagent {g.name}")
        price = snap.median if snap.median is not None else None
        if price is None or price <= 0:
            raise Reject(f"no price for reagent {g.name}")
        need = g.qty * crafts
        if need > supply_cap(snap.quantity, s):
            raise Reject(f"needs {need} {g.name}, more than {s.max_supply_share_bp / 100:g} % of the "
                         f"{snap.quantity or 0} listed")
        reagent_lines.append(ReagentLine(g.item_id, g.name, g.qty, need, price, price * need, snap.quantity))
        cost += price * need

    units = r.qty_min * crafts
    min_spd = s.min_sales_per_day_craft
    sale = evaluate_sale(data, r.result_id, units, include_current_min=True, now=now, settings=s,
                         min_sales_per_day=min_spd)
    profit = sale.net_revenue - cost
    roi = roi_bp(profit, cost)
    if roi < s.min_roi_bp:
        raise Reject(f"net ROI {roi / 100:.1f} % is below the {s.min_roi_bp / 100:g} % minimum")
    invest = cost + sale.deposit.upfront
    if invest > s.max_exposure_per_item:
        raise Reject("exceeds the per-item exposure limit")

    risk, risk_notes = rate_risk(sale, roi, s)
    known = r.spell_id in s.known_recipes
    if not known:
        risk_notes.append("Recipe not marked as known: check that you have learned it.")
    lines = [CalcLine(f"{rl.name}: {rl.total_qty} x {fmt(rl.unit_price)}", -rl.total, False,
                      "current median price") for rl in reagent_lines]
    lines += sale.lines
    lines.append(CalcLine("Net profit", profit, False))
    lines.append(CalcLine(f"Deposit paid up front, refunded on sale ({sale.deposit.duration_hours} h)",
                          sale.deposit.upfront, True, "cash needed, not a cost"))
    assumptions = [
        "Reagents costed at the current median price; buying many units can cost more than the cheapest listing.",
        f"Output counted at the minimum yield of {r.qty_min} per craft"
        + (f" (the API says up to {r.qty_max})." if r.qty_max > r.qty_min else "."),
        "Reagents sold by vendors (e.g. flux) are costed at AH prices; buying them from a vendor may be cheaper.",
        f"You win {s.market_capture_bp / 100:g} % of the output's daily sales while listed as cheapest.",
        *sale.resale.explanation,
    ]
    if r.qty_min > 1 and kind is Kind.CRAFTING:
        assumptions.append(f"The API lists a yield of {r.qty_min} per craft; verify this in-game.")
    return Opportunity(
        kind=kind, key=f"{kind.name.lower()}:{r.spell_id}", name=r.name, item_id=r.result_id,
        buy_price=cost // crafts, max_buy_price=max_unit_cost_for_roi(sale.net_revenue, crafts, s),
        resale_price=sale.resale.price, quantity=crafts, output_units=units, total_investment=invest,
        net_profit=profit, roi_bp=roi, sales_per_day=sale.snapshot.sales_per_day or 0.0,
        visible_supply=sale.snapshot.quantity or 0, hold_hours=sale.hold_hours, risk=risk,
        data_time=min([sale.snapshot.observed_at]), lines=lines, reagents=reagent_lines,
        assumptions=assumptions, risks=risk_notes,
        reasons=[f"Reagents {fmt(cost // crafts)} per craft vs {fmt(sale.resale.price * r.qty_min)} "
                 f"conservative resale of the output.",
                 f"{r.result_name} sells about {sale.snapshot.sales_per_day:g}/day.",
                 f"Output's cheapest listing from {data.price_source.get(r.result_id, 'AHledger')} "
                 f"({sale.snapshot.observed_at.astimezone():%d %b %H:%M})."],
        recipe_known=known,
    )


def recipe_candidates(data: MarketData, now: datetime, s: Settings) -> tuple[list[Candidate], list[Rejection]]:
    cands: list[Candidate] = []
    rejected: list[Rejection] = []
    for prof, recipes in data.recipes.items():
        for r in recipes:
            kind = kind_for(r)
            if kind is Kind.SMELTING and not s.enable_smelting:
                continue
            if kind is Kind.CRAFTING and not s.enable_crafting:
                continue
            key = f"{kind.name.lower()}:{r.spell_id}"
            why = eligibility(r, s)
            if why:
                rejected.append(Rejection(kind, key, r.name, why))
                continue
            if data.examined is not None and r.result_id not in data.examined:
                rejected.append(Rejection(kind, key, r.name, data.skipped_reason.get(
                    r.result_id, "below the minimum ROI on a first check with current prices")))
                continue
            try:
                # Upper bound on crafts from reagent supply and exposure.
                cap = 10_000
                per_craft = 0
                for g in r.reagents:
                    snap = fresh_snapshot(data, g.item_id, now, s, f"reagent {g.name}")
                    if snap.median is None:
                        raise Reject(f"no price for reagent {g.name}")
                    cap = min(cap, supply_cap(snap.quantity, s) // g.qty)
                    per_craft += snap.median * g.qty
                out = fresh_snapshot(data, r.result_id, now, s, r.result_name)
                ref = out.median or out.min_buyout or 0
                dep = deposit_per_unit(duration_hours=min(s.deposit_rates_bp, key=s.deposit_rates_bp.get),
                                       listing_price=ref,
                                       vendor_sell=data.vendor_prices.get(r.result_id), settings=s)
                if dep is None:
                    raise Reject("deposit cannot be calculated (vendor price unknown)")
                cap = min(cap, exposure_cap(per_craft + dep * r.qty_min, s))
                if cap < 1:
                    raise Reject("quantity limits allow 0 crafts (supply share or exposure)")
                best = best_quantity(lambda q: _build(data, r, q, now, s), cap)

                def build(q: int, _r=r) -> Opportunity | None:
                    try:
                        return _build(data, _r, q, now, s)
                    except Reject:
                        return None

                cands.append(Candidate(best, build))
            except Reject as e:
                rejected.append(Rejection(kind, key, r.name, str(e)))
    return cands, rejected
