"""Run every enabled strategy over one scan's data and allocate the bankroll."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.engine.opportunity import Opportunity, Rejection
from app.engine.pricing import data_age_hours, is_fresh
from app.engine.sizing import Candidate, allocate
from app.models.market import MarketData
from app.models.settings import Settings
from app.strategies.flip import flip_candidates
from app.strategies.recipes import recipe_candidates


@dataclass
class StrategyResult:
    opportunities: list[Opportunity] = field(default_factory=list)
    rejections: list[Rejection] = field(default_factory=list)
    unallocated: list[Opportunity] = field(default_factory=list)  # viable but no capital left
    blocked_reason: str | None = None


def run_strategies(data: MarketData, now: datetime, settings: Settings) -> StrategyResult:
    res = StrategyResult()
    if not data.prices:
        res.blocked_reason = "No current price table: " + data.errors.get("pricetable", "not downloaded")
        return res
    if not is_fresh(data.prices_as_of, now, settings):
        age = data_age_hours(data.prices_as_of, now)
        res.blocked_reason = (f"Market data is stale ({age:.1f} h old, limit {settings.max_data_age_hours:g} h). "
                              "No trades are recommended on old prices.")
        return res

    cands: list[Candidate] = []
    if settings.enable_flips:
        c, r = flip_candidates(data, now, settings)
        cands += c
        res.rejections += r
    if settings.enable_smelting or settings.enable_crafting:
        c, r = recipe_candidates(data, now, settings)
        cands += c
        res.rejections += r

    res.opportunities = allocate(cands, settings)
    chosen = {o.key for o in res.opportunities}
    res.unallocated = [c.best for c in cands if c.best.key not in chosen]
    return res
