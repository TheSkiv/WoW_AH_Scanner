"""Quantity limits and bankroll allocation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from app.engine.opportunity import Opportunity
from app.models.settings import Settings


def supply_cap(visible_supply: int | None, settings: Settings) -> int:
    """Max units we may buy: share of visible supply, rounded down.
    10 listed at 20 % -> 2."""
    if not visible_supply or visible_supply <= 0:
        return 0
    return visible_supply * settings.max_supply_share_bp // 10_000


def exposure_cap(cash_per_unit: int, settings: Settings) -> int:
    """Max units so that cash tied up (cost + upfront deposit) stays within the
    per-item exposure limit and the investable capital."""
    if cash_per_unit <= 0:
        return 0
    limit = min(settings.max_exposure_per_item, settings.available_capital)
    return limit // cash_per_unit


@dataclass
class Candidate:
    """A sized opportunity plus a way to re-evaluate it at a smaller quantity."""

    best: Opportunity
    build: Callable[[int], Opportunity | None]


def sort_key(o: Opportunity) -> tuple:
    return (o.net_profit, o.roi_bp, o.sales_per_day)


def allocate(candidates: list[Candidate], settings: Settings) -> list[Opportunity]:
    """Greedy allocation in order of net profit, ROI, liquidity.

    Total investment never exceeds bankroll - cash reserve. A candidate that does
    not fit is shrunk to the largest quantity that fits and still passes every
    filter; otherwise it is skipped."""
    remaining = settings.available_capital
    chosen: list[Opportunity] = []
    for c in sorted(candidates, key=lambda c: sort_key(c.best), reverse=True):
        opp = c.best
        if opp.total_investment > remaining:
            opp = None
            for q in range(c.best.quantity - 1, 0, -1):
                trial = c.build(q)
                if trial is not None and trial.total_investment <= remaining:
                    opp = trial
                    break
        if opp is None:
            continue
        chosen.append(opp)
        remaining -= opp.total_investment
        if remaining <= 0:
            break
    return sorted(chosen, key=sort_key, reverse=True)
