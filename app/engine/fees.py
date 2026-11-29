"""Auction House cut and deposit mechanics (WoW Forever faction house).

Rules modelled (all editable in Settings):
* Cut: 5 % of the sale price, taken only when the auction sells. Rounded up.
* Deposit per auction: rate(duration) x basis, where basis is the vendor sell
  price x units (default) or the listing buyout x units. Minimum 1 copper.
  Rates: 2 h = 5 %, 8 h = 20 %, 24 h = 60 %.
* The deposit is refunded when the auction sells and lost when it expires or is
  cancelled. So the deposit's *cost* is only the deposits lost on rounds that do
  not sell; the first deposit is still cash you need up front.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from app.models.money import pct_of
from app.models.settings import Settings


def ah_cut(sale_price: int, settings: Settings) -> int:
    """House cut on a sale (guaranteed cost when the item sells)."""
    return pct_of(sale_price, settings.ah_cut_bp, round_up=True)


def deposit_per_unit(
    *, duration_hours: int, vendor_sell: int | None, listing_price: int, settings: Settings
) -> int | None:
    """Deposit for listing one unit for one duration. None when the basis is unknown."""
    rate = settings.deposit_rates_bp.get(duration_hours)
    if rate is None:
        raise ValueError(f"no deposit rate configured for {duration_hours} h")
    basis = vendor_sell if settings.deposit_basis == "vendor" else listing_price
    if basis is None:
        return None
    return max(settings.min_deposit, pct_of(basis, rate, round_up=True))


def expected_unsold_unit_rounds(qty: int, units_per_hour: float, duration_hours: int) -> float:
    """Sum over listing rounds of units still unsold when each round expires.

    We list all `qty` units, sell them at `units_per_hour`, and relist whatever
    expired. After round k, max(0, qty - rate*D*k) units are unsold and lose
    their deposit. Returns infinity when nothing sells."""
    if qty <= 0:
        return 0.0
    if units_per_hour <= 0:
        return math.inf
    per_round = units_per_hour * duration_hours
    total, k = 0.0, 1
    while True:
        left = qty - per_round * k
        if left <= 0:
            return total
        total += left
        k += 1


@dataclass(frozen=True)
class DepositPlan:
    duration_hours: int
    deposit_per_unit: int        # paid each time a unit is listed
    upfront: int                 # cash needed for the first listing of all units
    expected_loss: int           # deposits expected to be lost on expired rounds (estimate)
    expected_relists: float      # average number of extra listings per unit


def plan_deposit(
    *, qty: int, units_per_hour: float, vendor_sell: int | None, listing_price: int, settings: Settings
) -> DepositPlan | None:
    """Choose the duration with the lowest expected deposit loss.

    Ties go to the shortest duration. Returns None if the deposit basis is unknown
    or nothing is expected to sell."""
    durations = (
        [settings.fixed_duration_hours] if settings.fixed_duration_hours else sorted(settings.deposit_rates_bp)
    )
    best: DepositPlan | None = None
    for d in durations:
        dep = deposit_per_unit(duration_hours=d, vendor_sell=vendor_sell,
                               listing_price=listing_price, settings=settings)
        if dep is None:
            return None
        rounds = expected_unsold_unit_rounds(qty, units_per_hour, d)
        if math.isinf(rounds):
            continue
        plan = DepositPlan(
            duration_hours=d,
            deposit_per_unit=dep,
            upfront=dep * qty,
            expected_loss=math.ceil(dep * rounds),
            expected_relists=rounds / qty if qty else 0.0,
        )
        if best is None or plan.expected_loss < best.expected_loss:
            best = plan
    return best
