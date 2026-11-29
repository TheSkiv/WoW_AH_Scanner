"""Parser tests. Samples mirror live AHledger responses captured on 2026-11-29."""

from datetime import datetime, timezone

import pytest

from app.services.parsers import (
    ParseError,
    parse_crafting,
    parse_deals,
    parse_item_info,
    parse_prices,
    parse_pricetable,
    parse_signals,
    parse_tooltip,
)

PRICETABLE = (
    "AHL1|forever/pvp/alliance/eu|1795943492|4\n"
    "12359:1731:1725:4448:1831:2026:997:50000:134098\n"
    "249726:6941:3555:475:4972:5981:3195:100000:2885\n"
    "2772:302:296:1693:329:333:26:1579:148884\n"
    "999::::::::\n"
)

HEADER = {"market": "forever.pvp.alliance.eu", "marketLabel": "PvP Alliance EU", "marketStatus": "scanned",
          "pricesAsOf": "2026-11-29T07:15:25.000Z", "generatedAt": "2026-11-29T09:40:07.550Z",
          "page": "x", "attribution": {}, "notes": "", "filters": {}}


def test_pricetable():
    market, observed, rows, rep = parse_pricetable(PRICETABLE)
    assert market == "forever/pvp/alliance/eu"
    assert observed == datetime(2026, 11, 29, 9, 11, 32, tzinfo=timezone.utc)
    t = rows[12359]
    assert (t.median, t.min_buyout, t.quantity, t.median_7d) == (1731, 1725, 4448, 1831)
    assert t.sales_per_day == pytest.approx(13409.8)  # stored x10
    assert rows[999].median is None and rows[999].sales_per_day is None  # empty = unknown
    assert rep.rows == 4


def test_pricetable_bad_header():
    with pytest.raises(ParseError):
        parse_pricetable("<html>error</html>")
    with pytest.raises(ParseError):
        parse_pricetable("")


def test_deals():
    obj = {**HEADER, "medianBasis": "7d", "deals": [
        {"item": {"id": 8068, "name": "Crafted Heavy Shot", "quality": "COMMON"}, "minBuyout": 2, "median": 3,
         "median30d": 3, "referenceMedian": 5, "basis": "7d", "discount": 0.6, "quantity": 88019, "saving": 60,
         "salesPerDay": 172608.5, "assessment": "...", "observedAt": "2026-11-29T07:15:25.000Z"},
        {"item": {"name": "no id"}, "minBuyout": 1},
    ]}
    status, as_of, deals, rep = parse_deals(obj)
    assert status == "scanned" and as_of.hour == 7
    assert deals[0].item_id == 8068 and deals[0].reference_median == 5
    assert rep.skipped == 1


def test_signals():
    obj = {**HEADER, "totals": {}, "signals": [
        {"item": {"id": 12359, "name": "Thorium Bar"}, "fires": 0, "wins": 0, "hitRate": None, "firingNow": True,
         "fallingNow": False, "tested": False, "median": 1831, "base": 6209.6, "listed": 4448, "perDay": 13409.8}]}
    _, _, sig, _ = parse_signals(obj)
    assert sig[0].firing_now and not sig[0].tested and sig[0].hit_rate is None


def test_crafting():
    obj = {**HEADER, "recipes": [
        {"recipe": {"spellId": 3116, "name": "Coarse Weightstone", "profession": "Blacksmithing",
                    "skillRequired": 1, "acquisition": "trainer"},
         "result": {"id": 3240, "name": "Coarse Weightstone", "qtyMin": 1, "qtyMax": 1},
         "resultPrice": 100, "netValue": 95, "cost": 118, "margin": -23,
         "reagents": [{"id": 2836, "name": "Coarse Stone", "qty": 1, "price": 59},
                      {"id": 2589, "name": "Linen Cloth", "qty": 1, "price": 59}], "unpriced": []},
        {"recipe": {"spellId": 1}, "result": {}},  # malformed
    ]}
    _, _, recipes, rep = parse_crafting(obj)
    r = recipes[0]
    assert r.skill_required == 1 and r.result_id == 3240 and len(r.reagents) == 2
    assert rep.skipped == 1


def test_missing_fields_raise():
    with pytest.raises(ParseError):
        parse_deals({"deals": []})            # no marketStatus
    with pytest.raises(ParseError):
        parse_crafting({**HEADER})            # no recipes


def test_prices():
    obj = {"market": "forever.pvp.alliance.eu", "item": {"id": 249726, "name": "Azerothium Bar"},
           "latest": {"observedAt": "2026-11-29T09:47:05.000Z", "source": "Addon scan", "minBuyout": 3400,
                      "median": 6900, "quantity": 562, "auctions": 22, "median7d": 5134, "median30d": 5981},
           "sales": {"estimatedPerDay": 288.5, "windowDays": 7}, "range": "7d",
           "series": [{"t": "2026-11-29T09:00:00.000Z", "min": 3400, "median": 6033, "p25": 3555, "p75": 6944,
                       "quantity": 378, "auctions": 14},
                      {"t": "2026-11-22T10:00:00.000Z", "min": 3897, "median": 4265, "p25": 3897, "p75": 4798}]}
    h = parse_prices(obj)
    assert h.min_buyout == 3400 and h.median_7d == 5134 and h.sales_per_day == 288.5
    assert h.series[0].t < h.series[1].t  # sorted
    assert h.series[1].p25 == 3555


def test_prices_null_latest():
    h = parse_prices({"item": {"id": 5}, "latest": None, "series": []})
    assert h.min_buyout is None and h.series == ()


def test_item_info_and_tooltip():
    assert parse_item_info({"id": 12359, "name": "Thorium Bar", "vendorSell": 600,
                            "url": "https://ahledger.com/x"}) == (12359, "Thorium Bar", 600, "https://ahledger.com/x")
    assert parse_item_info({"id": 1, "url": "https://evil.example/"})[3] == ""
    assert parse_item_info({"id": 1, "name": "X"})[2] is None
    tt = parse_tooltip({"market": {}, "items": [{"id": 2772, "name": "Iron Ore",
                                                  "observedAt": "2026-11-29T09:49:32.000Z"}]})
    assert tt[2772][0] == "Iron Ore"
