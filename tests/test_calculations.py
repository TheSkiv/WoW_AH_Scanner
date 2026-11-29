"""Calculation tests. Expected values are worked out by hand in the comments."""

import pytest

from app.engine.fees import ah_cut, deposit_per_unit, expected_unsold_unit_rounds, plan_deposit
from app.engine.pricing import conservative_resale, daily_trend
from app.engine.sizing import exposure_cap, supply_cap
from app.models.money import fmt, gold, pct_of
from app.models.settings import Settings
from tests.factories import NOW, history, snapshot


@pytest.fixture
def s():
    return Settings()


# --- money ------------------------------------------------------------------

def test_gold_conversion():
    assert gold(1) == 10_000
    assert gold(100) - gold(20) == 800_000  # 80g investable


def test_format():
    assert fmt(12_345) == "1g 23s 45c"
    assert fmt(5) == "5c"
    assert fmt(10_000) == "1g"
    assert fmt(-150) == "-1s 50c"
    assert fmt(None) == "n/a"


def test_pct_rounding():
    assert pct_of(19, 500, round_up=True) == 1   # 0.95c -> 1c cost
    assert pct_of(19, 500, round_up=False) == 0


# --- AH cut -------------------------------------------------------------------

def test_ah_fee(s):
    assert ah_cut(10_000, s) == 500     # 5 % of 1g = 5s
    assert ah_cut(15_048, s) == 753     # 752.4 -> rounded up
    assert ah_cut(0, s) == 0


# --- deposits -----------------------------------------------------------------

def test_deposit_vendor_basis(s):
    # Thorium Bar vendorSell 600c: 2h 5 % = 30c, 8h 20 % = 120c, 24h 60 % = 360c
    assert deposit_per_unit(duration_hours=2, vendor_sell=600, listing_price=99_999, settings=s) == 30
    assert deposit_per_unit(duration_hours=8, vendor_sell=600, listing_price=99_999, settings=s) == 120
    assert deposit_per_unit(duration_hours=24, vendor_sell=600, listing_price=99_999, settings=s) == 360


def test_deposit_minimum_one_copper(s):
    assert deposit_per_unit(duration_hours=2, vendor_sell=1, listing_price=5, settings=s) == 1
    assert deposit_per_unit(duration_hours=2, vendor_sell=0, listing_price=5, settings=s) == 1


def test_deposit_listing_basis():
    s = Settings(deposit_basis="listing")
    assert deposit_per_unit(duration_hours=24, vendor_sell=600, listing_price=10_000, settings=s) == 6_000


def test_deposit_unknown_vendor_price_is_none(s):
    assert deposit_per_unit(duration_hours=2, vendor_sell=None, listing_price=100, settings=s) is None


def test_unsold_rounds():
    # 10 units, 1 sells/hour, 2 h auctions: unsold after rounds 8,6,4,2 -> 20 unit-rounds
    assert expected_unsold_unit_rounds(10, 1.0, 2) == pytest.approx(20)
    # 8 h auctions: 2 unsold after first round -> 2
    assert expected_unsold_unit_rounds(10, 1.0, 8) == pytest.approx(2)
    assert expected_unsold_unit_rounds(10, 1.0, 24) == 0
    assert expected_unsold_unit_rounds(10, 0.0, 24) == float("inf")


def test_plan_picks_cheapest_expected_duration(s):
    # vendor 600: 2h loss 20*30=600, 8h loss 2*120=240, 24h loss 0 -> 24 h
    p = plan_deposit(qty=10, units_per_hour=1.0, vendor_sell=600, listing_price=0, settings=s)
    assert p.duration_hours == 24 and p.expected_loss == 0 and p.upfront == 3_600


def test_plan_fast_seller_uses_short_auction(s):
    # 2 units at 2/h sell within the 2 h auction; all durations lose 0 -> shortest
    p = plan_deposit(qty=2, units_per_hour=2.0, vendor_sell=600, listing_price=0, settings=s)
    assert p.duration_hours == 2 and p.upfront == 60 and p.expected_loss == 0


# --- quantity and bankroll limits ---------------------------------------------

def test_supply_cap_twenty_percent(s):
    assert supply_cap(10, s) == 2
    assert supply_cap(4, s) == 0
    assert supply_cap(None, s) == 0


def test_exposure_cap(s):
    assert exposure_cap(gold(5), s) == 4        # 20g / 5g
    assert exposure_cap(gold(21), s) == 0
    small = Settings(bankroll=gold(30), cash_reserve=gold(20))
    assert exposure_cap(gold(5), small) == 2    # only 10g investable


def test_available_capital(s):
    assert s.available_capital == gold(80)


# --- conservative resale --------------------------------------------------------

def test_resale_takes_lowest_reference(s):
    snap = snapshot(1, median=15_500, m7=16_000)
    h = history(1, median=15_500, p25=15_200, p75=16_000)
    est = conservative_resale(snap, h, include_current_min=False, hold_hours=1, now=NOW, settings=s)
    # reference = min(16000, 15200, 15500) = 15200; 1 % undercut = 152 -> 15048
    assert est.reference == 15_200 and est.price == 15_048


def test_resale_includes_current_min_for_crafted_output(s):
    snap = snapshot(1, median=6_900, min_buyout=3_400, m7=5_134)
    h = history(1, median=6_900, p25=3_555, p75=6_944)
    s2 = Settings(max_reference_spread_bp=20_000)
    est = conservative_resale(snap, h, include_current_min=True, hold_hours=1, now=NOW, settings=s2)
    # Azerothium Bar example: cheapest listing 34s beats the 69s median -> 3400 - 34 = 3366
    assert est.reference == 3_400 and est.price == 3_366


def test_resale_falling_trend_haircut(s):
    snap = snapshot(1, median=10_000, m7=10_000)
    h = history(1, median=10_000, hours=24 * 7, daily_change=-0.05)
    assert daily_trend(h, NOW) < -0.03
    flat = conservative_resale(snap, history(1, median=10_000), include_current_min=False,
                               hold_hours=48, now=NOW, settings=s)
    falling = conservative_resale(snap, h, include_current_min=False, hold_hours=48, now=NOW, settings=s)
    assert falling.price < flat.price


def test_resale_insufficient_data(s):
    snap = snapshot(1, median=10_000)
    assert not conservative_resale(snap, None, include_current_min=False, hold_hours=1, now=NOW, settings=s).ok
    short = history(1, median=10_000, hours=2)
    est = conservative_resale(snap, short, include_current_min=False, hold_hours=1, now=NOW, settings=s)
    assert not est.ok and "fewer than 3" in est.problems[0]


def test_resale_rejects_erratic_prices(s):
    snap = snapshot(1, median=10_000)
    h = history(1, median=10_000, p25=5_000, p75=20_000)  # p75 is 300 % above p25
    est = conservative_resale(snap, h, include_current_min=False, hold_hours=1, now=NOW, settings=s)
    assert not est.ok and "erratic" in est.problems[0]
