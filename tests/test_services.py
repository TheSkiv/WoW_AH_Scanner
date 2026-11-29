"""Client, scanner and history tests (no network: fake HTTP session / fake client)."""

import threading
from datetime import timedelta

import pytest
import requests

from app.models.settings import Settings
from app.services.client import AhLedgerClient, ApiError, RateLimiter
from app.services.history import History
from app.services.scanner import ItemInfoCache, Scanner
from tests.factories import NOW


# --- HTTP client ----------------------------------------------------------------

class FakeResp:
    def __init__(self, status=200, text="{}", headers=None):
        self.status_code, self.text, self.headers = status, text, headers or {}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, dict(headers or {})))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def make_client(responses, key=""):
    sleeps = []
    t = [0.0]
    c = AhLedgerClient(key, session=FakeSession(responses), sleep=lambda s: (sleeps.append(s), t.__setitem__(0, t[0] + s)),
                       clock=lambda: t[0])
    return c, sleeps, t


def test_retry_after_on_429():
    c, sleeps, _ = make_client([FakeResp(429, headers={"Retry-After": "7"}), FakeResp(200, '{"ok": true}')])
    assert c.get_json("/health") == {"ok": True}
    assert 7 in sleeps


def test_exponential_backoff_on_timeouts():
    c, sleeps, _ = make_client([requests.Timeout(), requests.ConnectionError(), FakeResp(200, "{}")])
    c.get_json("/health")
    assert sleeps == [2, 4]


def test_gives_up_after_max_attempts():
    c, _, _ = make_client([FakeResp(503)] * 4)
    with pytest.raises(ApiError):
        c.get_json("/health")


def test_404_not_retried():
    c, _, _ = make_client([FakeResp(404, '{"error":"not found"}')])
    with pytest.raises(ApiError) as e:
        c.get_json("/v1/items/1")
    assert e.value.status == 404 and len(c.session.calls) == 1


def test_invalid_json():
    c, _, _ = make_client([FakeResp(200, "<html>")])
    with pytest.raises(ApiError):
        c.get_json("/health")


def test_cache_and_etag_revalidation():
    c, _, t = make_client([
        FakeResp(200, "AHL1|x|1|0", {"Cache-Control": "max-age=60", "ETag": '"abc"'}),
        FakeResp(304, "", {"Cache-Control": "max-age=60"}),
    ])
    assert c.pricetable("m") == "AHL1|x|1|0"
    assert c.pricetable("m") == "AHL1|x|1|0"          # served from cache, no request
    assert len(c.session.calls) == 1
    t[0] += 61
    assert c.pricetable("m") == "AHL1|x|1|0"          # 304 reuses body
    assert c.session.calls[1][1]["If-None-Match"] == '"abc"'


def test_only_ahledger_host():
    with pytest.raises(ApiError):
        AhLedgerClient.url("@evil.example/x")


def test_rate_limiter_window():
    t = [0.0]
    lim = RateLimiter(2, clock=lambda: t[0])
    lim.record(); lim.record()
    assert lim.delay_needed() == pytest.approx(60)
    t[0] = 61
    assert lim.delay_needed() == 0


def test_rate_depends_on_key_and_date():
    from datetime import datetime, timezone

    from app.services.client import request_rate
    before = datetime(2026, 12, 9, tzinfo=timezone.utc)
    after = datetime(2026, 12, 10, 1, tzinfo=timezone.utc)
    assert request_rate("", before) == 250
    assert request_rate("", after) == 25
    assert request_rate("ahlk_x", after) == 250


def test_api_key_header():
    c, _, _ = make_client([], key="ahlk_test")
    assert c.session.headers["Authorization"] == "Bearer ahlk_test"


# --- scanner end to end with a fake client ---------------------------------------

def series(median, p25, hours=48, now=NOW):
    return [{"t": (now - timedelta(hours=h)).isoformat(), "min": median, "median": median,
             "p25": p25, "p75": median, "quantity": 100} for h in range(hours, 0, -1)]


class FakeClient:
    """Mimics AhLedgerClient's endpoint methods with canned live-shaped data."""

    def __init__(self, pricetable_age_h=0.5, fail=(), now=NOW):
        self.now = now
        self.cancel_event = threading.Event()
        self.on_activity = None
        self.requests_made = 0
        self.fail = set(fail)
        self.age = pricetable_age_h

    def purge_expired(self):
        pass

    def cancel(self):
        self.cancel_event.set()

    def _maybe_fail(self, name):
        self.requests_made += 1
        if name in self.fail:
            raise ApiError(f"{name} down", 503)

    def pricetable(self, m):
        self._maybe_fail("pricetable")
        ts = int((self.now - timedelta(hours=self.age)).timestamp())
        rows = [
            "100:15500:10000:10:16000::::1000",   # flip candidate: 1g vs ~1.5g, 100/day
            "2772:300:296:1000:300::::20000",     # Iron Ore
            "3575:500:500:500:500::::2000",       # Iron Bar
            "11371:5000:5000:50:5000::::500",     # Dark Iron Bar
        ]
        return f"AHL1|forever/pvp/alliance/eu|{ts}|{len(rows)}\n" + "\n".join(rows)

    def deals(self, m, **p):
        self._maybe_fail("deals")
        return {"marketStatus": "scanned", "pricesAsOf": NOW.isoformat(), "deals": [
            {"item": {"id": 100, "name": "Test Flip"}, "minBuyout": 10000, "median": 15500,
             "referenceMedian": 16000, "quantity": 10, "salesPerDay": 100}]}

    def signals(self, m, **p):
        self._maybe_fail("signals")
        return {"marketStatus": "scanned", "signals": []}

    def crafting(self, m, prof):
        self._maybe_fail("crafting")
        if prof == "Mining":
            recipes = [
                {"recipe": {"spellId": 3307, "name": "Smelt Iron", "profession": "Mining", "skillRequired": 125,
                            "acquisition": "trainer"},
                 "result": {"id": 3575, "name": "Iron Bar", "qtyMin": 1, "qtyMax": 1},
                 "reagents": [{"id": 2772, "name": "Iron Ore", "qty": 1}]},
                {"recipe": {"spellId": 15292, "name": "Smelt Dark Iron", "profession": "Mining",
                            "skillRequired": 230, "acquisition": "trainer"},
                 "result": {"id": 11371, "name": "Dark Iron Bar", "qtyMin": 1, "qtyMax": 1},
                 "reagents": [{"id": 11370, "name": "Dark Iron Ore", "qty": 8}]},
            ]
        else:
            recipes = []
        return {"marketStatus": "scanned", "recipes": recipes}

    def prices(self, m, item_id, range_="7d"):
        self._maybe_fail("prices")
        med = {100: 15500, 3575: 500}.get(item_id, 1000)
        p25 = {100: 15200}.get(item_id, med)
        return {"item": {"id": item_id, "name": f"item {item_id}"},
                "latest": {"observedAt": self.now.isoformat(), "median": med, "median7d": med},
                "series": series(med, p25, now=self.now)}

    def item(self, item_id):
        self._maybe_fail("item")
        return {"id": item_id, "name": f"item {item_id}", "vendorSell": 200,
                "url": f"https://ahledger.com/items/{item_id}"}


@pytest.fixture
def cache(tmp_path):
    return ItemInfoCache(tmp_path / "items.json")


def test_scan_end_to_end(cache):
    out = Scanner(FakeClient(), Settings(), cache).scan(now=lambda: NOW)
    keys = {o.key for o in out.result.opportunities}
    assert "flip:100" in keys and "smelting:3307" in keys
    assert not any("15292" in k for k in keys)                       # Dark Iron never
    assert any(r.key == "smelting:15292" and "Dark Iron" in r.reason for r in out.result.rejections)
    assert sum(o.total_investment for o in out.result.opportunities) <= Settings().available_capital
    assert all(o.url.startswith("https://ahledger.com/") for o in out.result.opportunities)
    assert cache.items[100]["vendorSell"] == 200


def test_scan_pricetable_down_marks_unavailable(cache):
    out = Scanner(FakeClient(fail={"pricetable"}), Settings(), cache).scan(now=lambda: NOW)
    assert not out.result.opportunities
    assert "pricetable" in out.errors and out.result.blocked_reason


def test_scan_stale_data_recommends_nothing(cache):
    out = Scanner(FakeClient(pricetable_age_h=5), Settings(), cache).scan(now=lambda: NOW)
    assert not out.result.opportunities and "stale" in out.result.blocked_reason


def test_scan_history_endpoint_down_rejects_for_missing_data(cache):
    out = Scanner(FakeClient(fail={"prices"}), Settings(), cache).scan(now=lambda: NOW)
    assert not out.result.opportunities
    assert any("insufficient data" in r.reason for r in out.result.rejections)


def test_scan_optional_endpoints_down_still_runs(cache):
    out = Scanner(FakeClient(fail={"deals", "signals", "crafting"}), Settings(), cache).scan(now=lambda: NOW)
    assert {"deals", "signals"} <= set(out.errors)
    assert "flip:100" in {o.key for o in out.result.opportunities}  # found from the price table


# --- history -----------------------------------------------------------------------

def test_history_new_disappeared_and_outcomes(cache, tmp_path):
    h = History(tmp_path / "h.db")
    out1 = Scanner(FakeClient(), Settings(), cache).scan(now=lambda: NOW)
    rec1 = h.record(out1)
    assert rec1.new_keys == {o.key for o in out1.result.opportunities}

    later = NOW + timedelta(days=4)
    out2 = Scanner(FakeClient(fail={"prices"}), Settings(), cache).scan(now=lambda: later)
    out2.result.blocked_reason = None  # treat as a valid scan with no opportunities
    out2.data.prices_as_of = later
    rec2 = h.record(out2)
    assert {k for k, _ in rec2.disappeared} == rec1.new_keys
    rows = h.opportunities()
    assert all(r[9] is not None for r in rows)  # observed median recorded after the hold
    assert len(h.scans()) == 2


def test_notification_dedup(cache, tmp_path):
    h = History(tmp_path / "h.db")
    opps = Scanner(FakeClient(), Settings(), cache).scan(now=lambda: NOW).result.opportunities
    assert h.to_notify(opps) == opps
    h.mark_notified(opps)
    assert h.to_notify(opps) == []
    o = opps[0]
    o.buy_price = int(o.buy_price * 0.9)  # price moved 10 %
    assert h.to_notify(opps) == [o]


def test_item_details_give_up_after_two_tries():
    c, sleeps, _ = make_client([requests.Timeout(), requests.Timeout(), FakeResp(200, "{}")])
    with pytest.raises(ApiError):
        c.prices("m", 1)
    assert len(c.session.calls) == 2 and sleeps == [2]


class SlowItemClient(FakeClient):
    def __init__(self, slow_id, **kw):
        super().__init__(**kw)
        self.slow_id = slow_id
        self.price_calls = []

    def prices(self, m, item_id, range_="7d"):
        self.price_calls.append(item_id)
        if item_id == self.slow_id:
            raise ApiError("network error: ReadTimeout")
        return super().prices(m, item_id, range_)


def test_slow_item_is_skipped_on_the_next_scan(cache):
    c1 = SlowItemClient(100)
    Scanner(c1, Settings(), cache).scan(now=lambda: NOW)
    assert 100 in c1.price_calls and "slow_until" in cache.items[100]
    c2 = SlowItemClient(100)
    out = Scanner(c2, Settings(), cache).scan(now=lambda: NOW)
    assert 100 not in c2.price_calls                       # not retried for an hour
    assert "too slow" in out.errors["prices:100"]
    assert "smelting:3307" in {o.key for o in out.result.opportunities}  # rest of the scan unaffected


def test_detail_time_limit(cache, monkeypatch):
    from app.services import scanner as S
    monkeypatch.setattr(S, "DETAIL_BUDGET_SECONDS", -1)    # limit already reached
    c = SlowItemClient(-1)
    out = Scanner(c, Settings(), cache).scan(now=lambda: NOW)
    assert c.price_calls == []
    assert any("time limit" in v for v in out.errors.values())
    assert not out.result.opportunities                    # no history -> nothing recommended
