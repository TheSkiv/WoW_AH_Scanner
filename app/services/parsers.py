"""Parsers for AHledger API responses.

Field names were taken from live responses on 2026-11-29 (see docs/api_findings.md),
not only from the documentation, which differs in places (e.g. price-table rows are
newline-separated, not colon-separated).

Parsers never invent values: missing or malformed fields become None, and rows that
lack an identifier are skipped and counted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.models.market import (
    Deal,
    PriceHistory,
    PriceSnapshot,
    Reagent,
    Recipe,
    SeriesPoint,
    Signal,
)


class ParseError(ValueError):
    """Response does not have the expected structure."""


@dataclass
class ParseReport:
    rows: int = 0
    skipped: int = 0


# --- primitives -------------------------------------------------------------

def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value))
    if isinstance(value, str) and value.strip():
        try:
            return int(round(float(value)))
        except ValueError:
            return None
    return None


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _require(obj: Any, key: str, kind: type) -> Any:
    if not isinstance(obj, dict) or key not in obj or not isinstance(obj[key], kind):
        raise ParseError(f"missing or invalid '{key}'")
    return obj[key]


def market_header(obj: dict) -> tuple[str, datetime | None, datetime | None]:
    """Common header of market-tool responses: (status, pricesAsOf, generatedAt)."""
    status = obj.get("marketStatus")
    if not isinstance(status, str):
        raise ParseError("missing 'marketStatus'")
    return status, parse_time(obj.get("pricesAsOf")), parse_time(obj.get("generatedAt"))


# --- price table (plain text) -------------------------------------------------

def parse_pricetable(text: str) -> tuple[str, datetime, dict[int, PriceSnapshot], ParseReport]:
    """Parse /v1/pricetable/{market}.

    Header: ``AHL1|<market/with/slashes>|<unix time>|<row count>``
    Row:    ``id:median:minBuyout:qty:median7d:median30d:low30d:high30d:salesPerDay*10``
    Empty field = unknown.
    """
    lines = [ln.strip() for ln in text.replace("\r", "").split("\n") if ln.strip()]
    if not lines:
        raise ParseError("empty price table")
    head = lines[0].split("|")
    if len(head) != 4 or head[0] != "AHL1":
        raise ParseError(f"unexpected price table header: {lines[0][:60]!r}")
    market = head[1]
    try:
        observed = datetime.fromtimestamp(int(head[2]), tz=timezone.utc)
        declared = int(head[3])
    except ValueError as e:
        raise ParseError("bad price table header numbers") from e

    report = ParseReport()
    out: dict[int, PriceSnapshot] = {}
    for line in lines[1:]:
        parts = line.split(":")
        if len(parts) != 9:
            report.skipped += 1
            continue
        item_id = _int(parts[0])
        if item_id is None:
            report.skipped += 1
            continue
        vals = [_int(p) if p != "" else None for p in parts[1:8]]
        spd_raw = _int(parts[8]) if parts[8] != "" else None
        out[item_id] = PriceSnapshot(
            item_id=item_id,
            median=vals[0],
            min_buyout=vals[1],
            quantity=vals[2],
            median_7d=vals[3],
            median_30d=vals[4],
            low_30d=vals[5],
            high_30d=vals[6],
            sales_per_day=None if spd_raw is None else spd_raw / 10,
            observed_at=observed,
        )
        report.rows += 1
    if report.rows + report.skipped != declared:
        # Not fatal, but worth knowing: the table may have been truncated.
        report.skipped += max(0, declared - report.rows - report.skipped)
    return market, observed, out, report


# --- deals ---------------------------------------------------------------------

def parse_deals(obj: dict) -> tuple[str, datetime | None, list[Deal], ParseReport]:
    status, as_of, _ = market_header(obj)
    rows = _require(obj, "deals", list)
    report = ParseReport()
    out: list[Deal] = []
    for r in rows:
        item = r.get("item") if isinstance(r, dict) else None
        item_id = _int(item.get("id")) if isinstance(item, dict) else None
        mb, med, ref, qty = (_int(r.get(k)) for k in ("minBuyout", "median", "referenceMedian", "quantity"))
        if item_id is None or None in (mb, med, ref, qty):
            report.skipped += 1
            continue
        out.append(Deal(item_id, str(item.get("name", "")), mb, med, ref, qty,
                        _float(r.get("salesPerDay")), parse_time(r.get("observedAt"))))
        report.rows += 1
    return status, as_of, out, report


# --- signals -------------------------------------------------------------------

def parse_signals(obj: dict) -> tuple[str, datetime | None, list[Signal], ParseReport]:
    status, as_of, _ = market_header(obj)
    rows = _require(obj, "signals", list)
    report = ParseReport()
    out: list[Signal] = []
    for r in rows:
        item = r.get("item") if isinstance(r, dict) else None
        item_id = _int(item.get("id")) if isinstance(item, dict) else None
        if item_id is None:
            report.skipped += 1
            continue
        out.append(Signal(
            item_id=item_id,
            name=str(item.get("name", "")),
            firing_now=bool(r.get("firingNow")),
            falling_now=bool(r.get("fallingNow")),
            tested=bool(r.get("tested")),
            hit_rate=_float(r.get("hitRate")),
            median=_int(r.get("median")),
            base=_float(r.get("base")),
            listed=_int(r.get("listed")),
            per_day=_float(r.get("perDay")),
        ))
        report.rows += 1
    return status, as_of, out, report


# --- crafting ------------------------------------------------------------------

def parse_crafting(obj: dict) -> tuple[str, datetime | None, list[Recipe], ParseReport]:
    """Parse recipe definitions. Prices in this response are deliberately ignored:
    they are scan medians and lag the newest scan; current prices come from the
    price table."""
    status, as_of, _ = market_header(obj)
    rows = _require(obj, "recipes", list)
    report = ParseReport()
    out: list[Recipe] = []
    for r in rows:
        try:
            rec, res = r["recipe"], r["result"]
            spell = _int(rec.get("spellId"))
            skill = _int(rec.get("skillRequired"))
            rid = _int(res.get("id"))
            qmin, qmax = _int(res.get("qtyMin")), _int(res.get("qtyMax"))
            reagents = []
            for g in r.get("reagents") or []:
                gid, gq = _int(g.get("id")), _int(g.get("qty"))
                if gid is None or gq is None or gq <= 0:
                    raise KeyError("reagent")
                reagents.append(Reagent(gid, str(g.get("name", "")), gq))
        except (KeyError, TypeError, AttributeError):
            report.skipped += 1
            continue
        if None in (spell, skill, rid, qmin, qmax) or qmin <= 0 or qmax < qmin or not reagents:
            report.skipped += 1
            continue
        out.append(Recipe(spell, str(rec.get("name", "")), str(rec.get("profession", "")), skill,
                          str(rec.get("acquisition", "unknown")), rid, str(res.get("name", "")),
                          qmin, qmax, tuple(reagents)))
        report.rows += 1
    return status, as_of, out, report


# --- per-item prices -----------------------------------------------------------

def parse_prices(obj: dict) -> PriceHistory:
    item = _require(obj, "item", dict)
    item_id = _int(item.get("id"))
    if item_id is None:
        raise ParseError("missing item id")
    latest = obj.get("latest") or {}
    sales = obj.get("sales") or {}
    series = []
    for p in obj.get("series") or []:
        t = parse_time(p.get("t")) if isinstance(p, dict) else None
        if t is None:
            continue
        series.append(SeriesPoint(t, _int(p.get("min")), _int(p.get("median")), _int(p.get("p25")),
                                  _int(p.get("p75")), _int(p.get("quantity"))))
    series.sort(key=lambda s: s.t)
    return PriceHistory(
        item_id=item_id,
        name=str(item.get("name", "")),
        observed_at=parse_time(latest.get("observedAt")),
        min_buyout=_int(latest.get("minBuyout")),
        median=_int(latest.get("median")),
        quantity=_int(latest.get("quantity")),
        median_7d=_int(latest.get("median7d")),
        sales_per_day=_float(sales.get("estimatedPerDay")),
        series=tuple(series),
    )


def parse_item_info(obj: dict) -> tuple[int, str, int | None, str]:
    """/v1/items/{id}?game=forever: returns (id, name, vendor sell price or None, page url).

    Live field name is ``vendorSell`` (copper). Absent -> None, never guessed."""
    item_id = _int(obj.get("id"))
    if item_id is None:
        raise ParseError("missing item id")
    url = obj.get("url")
    url = url if isinstance(url, str) and url.startswith("https://ahledger.com/") else ""
    return item_id, str(obj.get("name", "")), _int(obj.get("vendorSell")), url


def parse_tooltip(obj: dict) -> dict[int, tuple[str, datetime | None]]:
    """/v1/tooltip/{dotted market}?items=...: item id -> (name, observedAt).

    Note: the docs say this endpoint takes a slashed market id; live it only
    accepts the dotted id."""
    items = _require(obj, "items", list)
    out: dict[int, tuple[str, datetime | None]] = {}
    for it in items:
        iid = _int(it.get("id")) if isinstance(it, dict) else None
        if iid is not None:
            out[iid] = (str(it.get("name", "")), parse_time(it.get("observedAt")))
    return out
