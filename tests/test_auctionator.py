"""Auctionator SavedVariables reader and price overlay."""

from datetime import datetime, timedelta, timezone

import cbor2

from app.models.settings import Settings
from app.services.auctionator import (
    AuctionatorSource,
    apply_to_market,
    day_number,
    find_saved_variables,
    load,
)
from app.services.luasv import parse_saved_variables
from app.services.scanner import reevaluate
from tests.factories import NOW, history, market, snapshot


def lua_bytes(b: bytes) -> bytes:
    """Escape bytes the way WoW writes SavedVariables strings."""
    out = bytearray(b'"')
    for c in b:
        if c == 0x22:
            out += b'\\"'
        elif c == 0x5C:
            out += b"\\\\"
        elif c == 0x0A:
            out += b"\\n"
        elif c == 0x0D:
            out += b"\\r"
        elif c == 0:
            out += b"\\0"
        else:
            out.append(c)
    return bytes(out + b'"')


def make_file(tmp_path, scan_time: datetime, entries: dict, realm="PvP Alliance"):
    blob = cbor2.dumps({k.encode(): v for k, v in entries.items()})
    text = (
        b"\nAUCTIONATOR_CONFIG = {\n[\"x\"] = true,\n}\n"
        b"AUCTIONATOR_SAVEDVARS = {\n[\"TimeOfLastBrowseScan\"] = " + str(int(scan_time.timestamp())).encode() + b",\n}\n"
        b"AUCTIONATOR_PRICE_DATABASE = {\n[\"__dbversion\"] = 8,\n[\"" + realm.encode() + b"\"] = {\n"
        + lua_bytes(blob) + b", -- [1]\n[\"serialized\"] = true,\n},\n}\n"
        b"AUCTIONATOR_POSTING_HISTORY = {\n[\"100\"] = {\n{\n[\"price\"] = 14000,\n[\"quantity\"] = 2,\n"
        b"[\"time\"] = " + str(int(scan_time.timestamp())).encode() + b",\n}, -- [1]\n},\n}\n"
        b"AUCTIONATOR_VENDOR_PRICE_CACHE = {\n[\"100\"] = 500,\n[\"3575\"] = 200,\n}\n"
    )
    folder = tmp_path / "_forever_"
    f = folder / "WTF" / "Account" / "TEST" / "SavedVariables" / "Auctionator.lua"
    f.parent.mkdir(parents=True)
    f.write_bytes(text)
    return folder, f


def entry(price, qty, when: datetime):
    d = str(day_number(when.astimezone().date())).encode()
    return {b"m": price, b"h": {d: price}, b"l": {d: price}, b"a": {d: qty}}


def test_lua_parser_escapes_and_lists():
    sv = parse_saved_variables(b'A = {\n"x\\"y\\\\z\\n", 5, -1.5, true, nil, [7] = {}, ["k"] = "\\255\\0",\n}\n')
    a = sv["A"]
    assert a[1] == 'x"y\\z\n' and a[2] == 5 and a[3] == -1.5 and a[4] is True
    assert a["k"] == b"\xff\x00" and a[7] == {}


def test_load_real_layout(tmp_path):
    scan = NOW - timedelta(minutes=20)
    folder, f = make_file(tmp_path, scan, {"100": entry(9_000, 7, scan), "gr:15231:15": entry(5020, 1, scan),
                                            "p:42": entry(1, 1, scan)})
    assert find_saved_variables(folder) == [f]
    d = load(f, "PvP Alliance")
    assert d.full_scan_time == scan.replace(microsecond=0)
    it = d.items[100]
    assert (it.min_buyout, it.quantity) == (9_000, 7)
    assert it.observed_at == d.full_scan_time       # seen on the scan's day -> scan time
    assert "gr:15231:15" in d.gear and 42 not in d.items  # pets ignored
    assert d.vendor_prices == {100: 500, 3575: 200}
    assert d.postings[0].item_id == 100 and d.postings[0].quantity == 2


def test_missing_realm_reports_available(tmp_path):
    scan = NOW
    folder, _ = make_file(tmp_path, scan, {"100": entry(1, 1, scan)}, realm="Normal Horde")
    src = AuctionatorSource()
    assert src.refresh(str(folder), "PvP Alliance")
    assert "Normal Horde" in src.error
    assert not src.refresh(str(folder), "PvP Alliance")  # unchanged file: no reload


def test_overlay_uses_newer_own_scan(tmp_path):
    scan = NOW - timedelta(minutes=5)                     # AHledger table is 30 min old
    _, f = make_file(tmp_path, scan, {"100": entry(9_000, 7, scan)})
    m = market(prices=[snapshot(100, median=15_500, min_buyout=10_000, qty=10, m7=16_000)],
               histories=[history(100, median=15_500, p25=15_200, p75=16_000)])
    m.base_prices = dict(m.prices)
    n = apply_to_market(m, load(f, "PvP Alliance"), now=NOW, max_age_hours=3)
    assert n == 1 and m.prices[100].min_buyout == 9_000 and m.prices[100].quantity == 7
    assert m.price_source[100] == "Auctionator"
    assert m.prices[100].median == 15_500                 # AHledger's median kept
    assert m.vendor_prices[100] == 500


def test_overlay_ignores_older_or_stale_scan(tmp_path):
    old = NOW - timedelta(hours=2)                        # older than AHledger's 30 min
    _, f = make_file(tmp_path, old, {"100": entry(1, 99, old)})
    m = market(prices=[snapshot(100, median=15_500, min_buyout=10_000)])
    assert apply_to_market(m, load(f, "PvP Alliance"), now=NOW, max_age_hours=3) == 0
    assert m.prices[100].min_buyout == 10_000


def test_reevaluate_with_new_prices_changes_result(tmp_path):
    from tests.factories import deal
    m = market(prices=[snapshot(100, median=15_500, min_buyout=14_000, qty=10, m7=16_000)],
               histories=[history(100, median=15_500, p25=15_200, p75=16_000)],
               vendor={100: 500}, deals=[deal(100)])
    m.base_prices = dict(m.prices)
    s = Settings()
    assert not reevaluate(m, None, s, NOW).opportunities   # 14000 is too expensive
    scan = NOW - timedelta(minutes=5)
    _, f = make_file(tmp_path, scan, {"100": entry(9_000, 10, scan)})
    res = reevaluate(m, load(f, "PvP Alliance"), s, NOW)
    assert [o.key for o in res.opportunities] == ["flip:100"]
    assert any("Auctionator" in r for r in res.opportunities[0].reasons)
