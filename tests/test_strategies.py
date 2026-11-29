"""Strategy filter tests."""

from datetime import timedelta

import pytest

from app.engine.opportunity import Kind
from app.engine.sizing import Candidate, allocate
from app.models.money import gold
from app.models.settings import Settings
from app.strategies.flip import flip_candidates
from app.strategies.recipes import eligibility, recipe_candidates
from app.strategies.run import run_strategies
from tests.factories import NOW, deal, history, market, recipe, snapshot


def flip_market(buy=10_000, spd=100.0, qty=10, age_h=0.5, hist=True):
    return market(
        prices=[snapshot(100, median=15_500, min_buyout=buy, m7=16_000, qty=qty, spd=spd, age_h=age_h)],
        histories=[history(100, median=15_500, p25=15_200, p75=16_000)] if hist else [],
        vendor={100: 500},
        deals=[deal(100)],
    )


def test_flip_hand_checked():
    cands, rej = flip_candidates(flip_market(), NOW, Settings())
    assert not rej
    o = cands[0].best
    # qty: 20 % of 10 listed = 2. Buying 2 of 10 walks the book from the cheapest (10000)
    # toward the 25th percentile (15200): average 10000 + ceil(5200 x 2 x 2/10) = 12080.
    # resale 15048, cut 753/unit, deposit loss 0 -> net revenue 2*(15048-753) = 28590
    # cost 24160 -> profit 4430, ROI 18.33 %
    assert o.quantity == 2
    assert o.buy_price == 12_080
    assert o.resale_price == 15_048
    assert o.net_profit == 4_430
    assert o.roi_bp == 1_833
    assert o.total_investment == 24_160 + 50  # + 2h deposit 25c/unit up front
    assert o.max_buy_price == 28_590 * 10_000 // (2 * 11_500)  # ROI exactly 15 %


def test_single_unit_costs_cheapest_listing():
    from app.strategies.flip import depth_prices
    assert depth_prices(10_000, 15_200, 1, 10) == (10_000, 10_000)
    assert depth_prices(354, 700, 542, 10_426) == (354 + 36, 354 + 72)
    assert depth_prices(500, 400, 5, 100) == (500, 500)  # p25 below cheapest: no walk-up


def test_erratic_prices_labelled_unreliable():
    m = flip_market()
    m.history[100] = history(100, median=15_500, p25=5_000, p75=20_000)
    cands, rej = flip_candidates(m, NOW, Settings())
    assert not cands and rej[0].reason.startswith("unreliable prices")


def test_unusually_high_roi_flagged():
    m = smelt_market(ore_price=100)  # 100c ore -> 495c bar: ROI ~ 370 %
    o = recipe_candidates(m, NOW, Settings())[0][0].best
    assert o.roi_bp > 15_000 and any("unusually high" in r for r in o.risks)


def test_reject_below_min_roi():
    # buy 13000: average 13880 for 2 units, profit 28590 - 27760 = 830 -> 3 %
    cands, rej = flip_candidates(flip_market(buy=13_000), NOW, Settings())
    assert not cands and "below the 15 % minimum" in rej[0].reason


def test_reject_flip_below_five_sales_per_day():
    cands, rej = flip_candidates(flip_market(spd=4.0), NOW, Settings())
    assert not cands and "below the 5/day minimum" in rej[0].reason


def test_reject_more_than_twenty_percent_of_supply():
    cands, rej = flip_candidates(flip_market(qty=4), NOW, Settings())  # 20 % of 4 = 0
    assert not cands and "0 units" in rej[0].reason


def test_exposure_limit_caps_quantity():
    s = Settings(max_exposure_per_item=gold(1) + 100)  # room for one 1g unit
    cands, _ = flip_candidates(flip_market(), NOW, s)
    assert cands[0].best.quantity == 1
    assert cands[0].best.total_investment <= s.max_exposure_per_item


def test_reject_exceeding_exposure():
    s = Settings(max_exposure_per_item=gold(0.5))
    cands, rej = flip_candidates(flip_market(), NOW, s)
    assert not cands and rej


def test_reject_insufficient_data():
    cands, rej = flip_candidates(flip_market(hist=False), NOW, Settings())
    assert not cands and "insufficient data" in rej[0].reason


def test_reject_stale_item_data():
    cands, rej = flip_candidates(flip_market(age_h=5), NOW, Settings())
    assert not cands and "stale" in rej[0].reason


def test_stale_market_blocks_everything():
    m = flip_market()
    m.prices_as_of = NOW - timedelta(hours=6)
    res = run_strategies(m, NOW, Settings())
    assert res.blocked_reason and not res.opportunities


def test_preserve_cash_reserve():
    s = Settings()
    base = flip_candidates(flip_market(), NOW, s)[0][0].best
    cands = []
    for i in range(10):  # ten 18g opportunities -> only 4 fit in 80g
        o = base.__class__(**{**base.__dict__, "key": f"k{i}", "total_investment": gold(18)})
        cands.append(Candidate(o, lambda q: None))
    chosen = allocate(cands, s)
    total = sum(o.total_investment for o in chosen)
    assert total <= s.bankroll - s.cash_reserve
    assert len(chosen) == 4


def test_allocation_shrinks_to_fit():
    s = Settings(bankroll=gold(1) + 5_000, cash_reserve=0)  # 1.5g available
    cands, _ = flip_candidates(flip_market(), NOW, Settings())
    chosen = allocate(cands, s)
    assert chosen[0].quantity == 1 and chosen[0].total_investment <= gold(1.5)


# --- recipes ------------------------------------------------------------------

def smelt_market(ore_price=300, bar=500, bar_spd=200.0):
    return market(
        prices=[snapshot(2772, median=ore_price, qty=1000), snapshot(3575, median=bar, m7=bar, qty=500, spd=bar_spd)],
        histories=[history(3575, median=bar)],
        vendor={3575: 200},
        recipes={"Mining": [recipe(3307, "Smelt Iron", "Mining", 125, 3575, [(2772, "Iron Ore", 1)],
                                   result_name="Iron Bar")]},
    )


def test_smelting_conversion_hand_checked():
    cands, rej = recipe_candidates(smelt_market(), NOW, Settings())
    assert not rej
    o = cands[0].best
    assert o.kind is Kind.SMELTING
    # Bar resale: min(500, 500, 500, cheapest 500) - 1 % = 495; cut ceil(24.75) = 25
    # per craft: revenue 495 - 25 = 470, ore 300 -> profit 170, ROI 56.66 %
    assert o.resale_price == 495
    n = o.quantity
    dep_loss = -next(l.copper for l in o.lines if l.label.startswith("Deposits lost"))
    assert o.net_profit == (470 - 300) * n - dep_loss
    assert o.roi_bp == o.net_profit * 10_000 // (300 * n)
    # chosen quantity maximises profit: neighbours are not better
    build = cands[0].build
    for q in (n - 1, n + 1):
        other = build(q)
        assert other is None or other.net_profit <= o.net_profit


def test_small_lot_has_no_deposit_loss():
    cands, _ =recipe_candidates(smelt_market(), NOW, Settings())
    one = cands[0].build(1)
    # 1 bar at 200/day x 25 % capture sells in ~0.5 h, inside a 2 h auction
    assert one.net_profit == 170 and one.roi_bp == 5_666


def test_smelting_unprofitable_rejected():
    cands, rej = recipe_candidates(smelt_market(ore_price=450), NOW, Settings())
    assert not cands and "below the 15 % minimum" in rej[0].reason


def test_crafting_reagent_costs():
    m = market(
        prices=[snapshot(1, median=1_000, qty=1000), snapshot(2, median=50, qty=1000),
                snapshot(9, median=10_000, qty=100, spd=50.0)],
        histories=[history(9, median=10_000)],
        vendor={9: 2_000},
        recipes={"Blacksmithing": [recipe(1, "Test Helm", "Blacksmithing", 200, 9,
                                          [(1, "Bar", 6), (2, "Flux", 2)])]},
    )
    o = recipe_candidates(m, NOW, Settings())[0][0].best
    # reagents per craft: 6*1000 + 2*50 = 6100
    assert o.buy_price == 6_100
    assert sum(r.total for r in o.reagents) == 6_100 * o.quantity
    assert {r.name: r.total_qty for r in o.reagents} == {"Bar": 6 * o.quantity, "Flux": 2 * o.quantity}


@pytest.mark.parametrize("skill,ok", [(225, True), (226, False)])
def test_blacksmithing_skill_limit(skill, ok):
    r = recipe(1, "X", "Blacksmithing", skill, 9, [(1, "Bar", 1)])
    assert (eligibility(r, Settings()) is None) is ok


def test_dark_iron_excluded():
    s = Settings()
    assert "Dark Iron" in eligibility(recipe(1, "Smelt Dark Iron", "Mining", 230, 9,
                                             [(1, "Dark Iron Ore", 8)]), s)
    # a Blacksmithing recipe that uses Dark Iron bars is excluded too
    assert "Dark Iron" in eligibility(recipe(2, "Dark Iron Pulverizer", "Blacksmithing", 220, 9,
                                             [(1, "Dark Iron Bar", 18)]), s)


def test_mining_non_smelting_and_skill():
    s = Settings()
    assert eligibility(recipe(1, "Lodestone", "Mining", 1, 9, [(1, "Copper Bar", 1)]), s) == "not a smelting recipe"
    assert "needs Mining" in eligibility(recipe(1, "Smelt Future", "Mining", 300, 9, [(1, "Ore", 1)]), s)


def test_only_known_recipes():
    s = Settings(only_known_recipes=True, known_recipes=[5])
    assert eligibility(recipe(4, "Smelt Iron", "Mining", 125, 9, [(1, "Ore", 1)]), s)
    assert eligibility(recipe(5, "Smelt Iron", "Mining", 125, 9, [(1, "Ore", 1)]), s) is None


def test_missing_reagent_price_rejected():
    m = smelt_market()
    del m.prices[2772]
    cands, rej = recipe_candidates(m, NOW, Settings())
    assert not cands and "no current price" in rej[0].reason
