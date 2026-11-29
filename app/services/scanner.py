"""One market scan: download, prefilter, fetch item details, run strategies."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from app.models.market import Deal, MarketData
from app.models.settings import Settings
from app.services.client import AhLedgerClient, ApiError, Cancelled
from app.services.parsers import (
    ParseError,
    parse_crafting,
    parse_deals,
    parse_item_info,
    parse_prices,
    parse_pricetable,
    parse_signals,
)
from app.services.auctionator import AuctionatorData, apply_to_market
from app.strategies.recipes import eligibility
from app.strategies.run import StrategyResult, run_strategies

log = logging.getLogger(__name__)

PROFESSIONS = ("Blacksmithing", "Mining")
MAX_FLIP_CANDIDATES = 40
MAX_RECIPE_CANDIDATES = 30
DETAIL_BUDGET_SECONDS = 180      # stop fetching item details after this; the rest are skipped
SLOW_ITEM_SKIP = timedelta(hours=1)  # items whose details timed out are skipped for a while
MARKET_PAGE = "https://ahledger.com/markets/{slashed}"

Progress = Callable[[str, int, int], None]  # (message, done, total)


@dataclass
class ScanOutcome:
    started: datetime
    finished: datetime
    data: MarketData
    result: StrategyResult
    errors: dict[str, str] = field(default_factory=dict)
    requests: int = 0
    cancelled: bool = False


class ItemInfoCache:
    """Vendor sell prices, names and page links: static game data, kept on disk."""

    def __init__(self, path: Path):
        self.path = path
        self.items: dict[int, dict] = {}
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.items = {int(k): v for k, v in raw.items()}
            except (ValueError, OSError):
                log.warning("item cache unreadable, starting fresh")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({str(k): v for k, v in self.items.items()}), encoding="utf-8")


def rough_resale(median: int | None, m7: int | None, cheapest: int | None, s: Settings) -> int:
    vals = [v for v in (median, m7, cheapest) if v]
    if not vals:
        return 0
    ref = min(vals)
    return ref * (10_000 - s.undercut_bp) // 10_000 * (10_000 - s.ah_cut_bp) // 10_000


def prefilter_flips(data: MarketData, s: Settings, skip: set[int] = frozenset()) -> list[Deal]:
    """Cheap first pass over the whole price table plus the deals list.
    Only these items get the (rate-limited) history download. `skip` holds items
    recently found to have erratic prices (e.g. random-suffix gear sharing one id)."""
    scored: list[tuple[int, int]] = []
    deal_ids = {d.item_id for d in data.deals}
    for iid, p in data.prices.items():
        if iid in skip:
            continue
        if not p.min_buyout or not p.quantity or p.sales_per_day is None:
            continue
        if p.sales_per_day < s.min_sales_per_day_flip:
            continue
        cap = p.quantity * s.max_supply_share_bp // 10_000
        if cap < 1:
            continue
        resale = rough_resale(p.median, p.median_7d, None, s)
        if resale * 10_000 < p.min_buyout * (10_000 + s.min_roi_bp):
            continue
        units = min(cap, s.max_exposure_per_item // p.min_buyout)
        if units < 1:
            continue
        scored.append(((resale - p.min_buyout) * units, iid))
    # AHledger's own deals get a small boost so they are examined first among equals.
    scored.sort(key=lambda t: (t[0] * (5 if t[1] in deal_ids else 4)), reverse=True)
    chosen = [iid for _, iid in scored[:MAX_FLIP_CANDIDATES]]
    out = []
    for iid in chosen:
        p = data.prices[iid]
        out.append(Deal(iid, data.names.get(iid, ""), p.min_buyout, p.median or 0, p.median_7d or 0,
                        p.quantity or 0, p.sales_per_day, p.observed_at))
    return out


def prefilter_recipes(data: MarketData, s: Settings) -> tuple[set[int], dict[int, str]]:
    """Result item ids of eligible recipes whose rough margin can pass the ROI filter,
    plus the reason each other eligible recipe's result was not examined."""
    scored: list[tuple[int, int]] = []
    why: dict[int, str] = {}
    for recipes in data.recipes.values():
        for r in recipes:
            if eligibility(r, s):
                continue
            out = data.prices.get(r.result_id)
            if out is None:
                why[r.result_id] = f"no current price for {r.result_name}"
                continue
            if out.sales_per_day is None or out.sales_per_day < s.min_sales_per_day_craft:
                why[r.result_id] = (f"{r.result_name} sells {out.sales_per_day or 0:g}/day, below the "
                                    f"{s.min_sales_per_day_craft:g}/day minimum")
                continue
            cost = 0
            for g in r.reagents:
                p = data.prices.get(g.item_id)
                if p is None or not p.median:
                    why[r.result_id] = f"no current price for reagent {g.name}"
                    cost = None
                    break
                cost += p.median * g.qty
            if not cost:
                continue
            value = rough_resale(out.median, out.median_7d, out.min_buyout, s) * r.qty_min
            if value * 10_000 < cost * (10_000 + s.min_roi_bp):
                why[r.result_id] = "below the minimum ROI on a first check with current prices"
                continue
            scored.append((value - cost, r.result_id))
    scored.sort(reverse=True)
    chosen = {iid for _, iid in scored[:MAX_RECIPE_CANDIDATES]}
    for _, iid in scored[MAX_RECIPE_CANDIDATES:]:
        why[iid] = f"not among the {MAX_RECIPE_CANDIDATES} most promising recipes this scan"
    return chosen, why


class Scanner:
    def __init__(self, client: AhLedgerClient, settings: Settings, item_cache: ItemInfoCache,
                 auctionator: "AuctionatorData | None" = None):
        self.client = client
        self.s = settings
        self.items = item_cache
        self.auctionator = auctionator

    def scan(self, progress: Progress | None = None, now: Callable[[], datetime] | None = None) -> ScanOutcome:
        clock = now or (lambda: datetime.now(timezone.utc))
        report = progress or (lambda *_: None)
        started = clock()
        start_requests = self.client.requests_made
        m = self.s.market_id
        data = MarketData(fetched_at=started)
        errors = data.errors
        cancelled = False
        try:
            report("Downloading price table", 0, 1)
            try:
                _, observed, prices, rep = parse_pricetable(self.client.pricetable(m))
                data.prices, data.prices_as_of = prices, observed
                data.base_prices = dict(prices)
                if rep.skipped:
                    log.warning("price table: %d rows skipped", rep.skipped)
                if self.auctionator is not None:
                    n = apply_to_market(data, self.auctionator, now=clock(),
                                        max_age_hours=self.s.max_data_age_hours)
                    log.info("Auctionator overlay: %d items use your own scan", n)
            except (ApiError, ParseError) as e:
                errors["pricetable"] = str(e)

            if data.prices:
                self._download_optional(data, report)
                self._download_details(data, report)
        except Cancelled:
            cancelled = True
            errors["scan"] = "cancelled"

        for iid, info in self.items.items.items():
            if info.get("name"):
                data.names.setdefault(iid, info["name"])
        if cancelled:
            result = StrategyResult(blocked_reason="Scan cancelled")
        else:
            report("Calculating opportunities", 0, 1)
            result = run_strategies(data, clock(), self.s)
            self._remember_erratic(result, clock())
            page = MARKET_PAGE.format(slashed=m.replace(".", "/"))
            for o in result.opportunities + result.unallocated:
                o.url = data.urls.get(o.item_id) or page
        self.client.purge_expired()
        return ScanOutcome(started, clock(), data, result, dict(errors),
                           self.client.requests_made - start_requests, cancelled)

    def _remember_erratic(self, result: StrategyResult, now: datetime) -> None:
        """Skip items with erratic prices (usually random-suffix gear) for 24 h."""
        until = (now + timedelta(hours=24)).isoformat()
        for rej in result.rejections:
            if rej.key.startswith("flip:") and rej.reason.startswith("unreliable prices"):
                iid = int(rej.key.split(":")[1])
                self.items.items.setdefault(iid, {"name": rej.name, "vendorSell": None, "url": ""})
                self.items.items[iid]["erratic_until"] = until
        self.items.save()

    # --- steps -------------------------------------------------------------------
    def _download_optional(self, data: MarketData, report: Progress) -> None:
        m = self.s.market_id
        if self.s.enable_flips:
            report("Downloading deals", 0, 1)
            try:
                _, _, deals, _ = parse_deals(self.client.deals(m, discount=15, units=5, sells=1,
                                                               sort="saving", limit=200))
                data.deals = deals
                for d in deals:
                    data.names[d.item_id] = d.name
            except (ApiError, ParseError) as e:
                data.errors["deals"] = str(e)
        report("Downloading market signals", 0, 1)
        try:
            _, _, data.signals, _ = parse_signals(self.client.signals(m, discount=20, days=7))
            for sgl in data.signals:
                data.names.setdefault(sgl.item_id, sgl.name)
        except (ApiError, ParseError) as e:
            data.errors["signals"] = str(e)
        wanted = []
        if self.s.enable_crafting:
            wanted.append("Blacksmithing")
        if self.s.enable_smelting:
            wanted.append("Mining")
        for prof in wanted:
            report(f"Downloading {prof} recipes", 0, 1)
            try:
                _, _, recipes, _ = parse_crafting(self.client.crafting(m, prof))
                data.recipes[prof] = recipes
                for r in recipes:
                    data.names.setdefault(r.result_id, r.result_name)
                    for g in r.reagents:
                        data.names.setdefault(g.item_id, g.name)
            except (ApiError, ParseError) as e:
                data.errors[f"crafting:{prof}"] = str(e)

    def _download_details(self, data: MarketData, report: Progress) -> None:
        m = self.s.market_id
        now = datetime.now(timezone.utc).isoformat()
        erratic = {iid for iid, info in self.items.items.items() if info.get("erratic_until", "") > now}
        flips = prefilter_flips(data, self.s, erratic) if self.s.enable_flips else []
        data.deals = flips
        recipe_ids, data.skipped_reason = prefilter_recipes(data, self.s)
        data.examined = set(recipe_ids)
        ids = [d.item_id for d in flips] + sorted(recipe_ids - {d.item_id for d in flips})
        slow = {iid for iid, info in self.items.items.items() if info.get("slow_until", "") > now}
        total = len(ids)
        started = time.monotonic()
        for i, iid in enumerate(ids):
            report(f"Item details {i + 1}/{total}", i, total)
            if iid in slow:
                data.errors[f"prices:{iid}"] = "skipped: AHledger was too slow for this item recently"
                continue
            if time.monotonic() - started > DETAIL_BUDGET_SECONDS:
                for rest in ids[i:]:
                    data.errors[f"prices:{rest}"] = "skipped: scan time limit reached (AHledger slow)"
                log.warning("detail time limit reached; %d items skipped", total - i)
                break
            try:
                h = parse_prices(self.client.prices(m, iid, "7d"))
                data.history[iid] = h
                if h.name:
                    data.names[iid] = h.name
            except (ApiError, ParseError) as e:
                data.errors[f"prices:{iid}"] = str(e)
                if "network error" in str(e) or "HTTP 5" in str(e):
                    until = (datetime.now(timezone.utc) + SLOW_ITEM_SKIP).isoformat()
                    self.items.items.setdefault(iid, {"name": "", "vendorSell": None, "url": ""})["slow_until"] = until
                    continue
            info = self.items.items.get(iid)
            if info is None or info.get("vendorSell") is None:
                try:
                    _, name, vendor, url = parse_item_info(self.client.item(iid))
                    info = {"name": name, "vendorSell": vendor, "url": url}
                    self.items.items[iid] = info
                except (ApiError, ParseError) as e:
                    data.errors[f"item:{iid}"] = str(e)
                    info = None
            if info:
                if info.get("vendorSell") is not None:
                    data.vendor_prices[iid] = info["vendorSell"]
                if info.get("url"):
                    data.urls[iid] = info["url"]
        self.items.save()
        report("Item details done", total, total)


def reevaluate(data: MarketData, auctionator: "AuctionatorData | None", settings: Settings,
               now: datetime) -> StrategyResult:
    """Recalculate opportunities from the last download with new Auctionator prices.
    No network requests."""
    if data.base_prices:
        data.prices = dict(data.base_prices)
    data.price_source = {}
    if auctionator is not None:
        apply_to_market(data, auctionator, now=now, max_age_hours=settings.max_data_age_hours)
    result = run_strategies(data, now, settings)
    page = MARKET_PAGE.format(slashed=settings.market_id.replace(".", "/"))
    for o in result.opportunities + result.unallocated:
        o.url = data.urls.get(o.item_id) or page
    return result
