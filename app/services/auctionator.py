"""Read the player's own Auctionator scans from WoW's SavedVariables.

File: <WoW>/_forever_/WTF/Account/<ACCOUNT>/SavedVariables/Auctionator.lua
WoW writes it on /reload, logout or exit.

AUCTIONATOR_PRICE_DATABASE[<realm>] is a list of CBOR blobs; merged, they map a
key to {m = cheapest buyout at the last scan, l/h = lowest/highest cheapest price
seen per day, a = most units seen per day}. Days count from 1 Jan 2020 (local
time). Keys: "12359" = item id, "gr:<id>:<suffix>" = random-suffix gear variant.
"""

from __future__ import annotations

import logging
import os
import string
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import cbor2

from app.services.luasv import LuaParseError, as_list, parse_saved_variables

log = logging.getLogger(__name__)

DAY0 = date(2020, 1, 1)


def day_number(d: date) -> int:
    return (d - DAY0).days


def day_date(n: int) -> date:
    return DAY0 + timedelta(days=n)


@dataclass(frozen=True)
class AuctionatorItem:
    key: str
    item_id: int
    min_buyout: int | None          # cheapest buyout at the last scan that saw it
    quantity: int | None            # most units seen on its latest day
    last_day: date | None           # latest day it was seen
    observed_at: datetime | None    # best estimate of when `min_buyout` was seen
    daily_low: dict[date, int] = field(default_factory=dict)
    daily_high: dict[date, int] = field(default_factory=dict)
    daily_qty: dict[date, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Posting:
    key: str
    item_id: int | None
    price: int        # buyout per unit
    quantity: int
    time: datetime


@dataclass
class AuctionatorData:
    path: Path
    file_time: datetime
    full_scan_time: datetime | None
    realm: str
    items: dict[int, AuctionatorItem] = field(default_factory=dict)
    gear: dict[str, AuctionatorItem] = field(default_factory=dict)
    postings: list[Posting] = field(default_factory=list)
    vendor_prices: dict[int, int] = field(default_factory=dict)
    realms: list[str] = field(default_factory=list)


class AuctionatorError(Exception):
    pass


# --- locating the file ----------------------------------------------------------

def candidate_wow_folders() -> list[Path]:
    roots = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")] if os.name == "nt" else []
    subdirs = ["Program Files (x86)", "Program Files", "Games", "Blizzard", ""]
    out = []
    for r in roots:
        for sub in subdirs:
            p = Path(r) / sub / "World of Warcraft" / "_forever_"
            if p.is_dir():
                out.append(p)
    return out


def find_saved_variables(forever_folder: Path) -> list[Path]:
    """All account-wide Auctionator.lua files, newest first."""
    wtf = Path(forever_folder) / "WTF" / "Account"
    if not wtf.is_dir():
        return []
    files = [p / "SavedVariables" / "Auctionator.lua" for p in wtf.iterdir() if p.is_dir()]
    files = [f for f in files if f.is_file()]
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)


# --- decoding ----------------------------------------------------------------------

def _s(v) -> str:
    return v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else str(v)


def _int(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(_s(v))
    except ValueError:
        return None


def _day_map(raw) -> dict[int, int]:
    """CBOR/Lua day tables -> {day number: value}. Empty tables may decode as lists."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        d, val = _int(k), _int(v)
        if d is not None and val is not None:
            out[d] = val
    return out


def _decode_realm(raw) -> dict:
    """Realm entry: serialized list of CBOR parts, or a plain (deserialized) table."""
    if isinstance(raw, (bytes, str)):
        blob = raw if isinstance(raw, bytes) else raw.encode("latin-1")
        return cbor2.loads(blob)
    if not isinstance(raw, dict):
        return {}
    if raw.get("serialized") or isinstance(raw.get(1), (bytes, str)):
        merged: dict = {}
        for part in as_list(raw):
            if isinstance(part, dict):
                merged.update(_decode_realm(part))
            else:
                blob = part if isinstance(part, bytes) else part.encode("latin-1")
                merged.update(cbor2.loads(blob))
        return merged
    return raw


def _make_item(key: str, entry: dict, scan_time: datetime | None, scan_day: int | None) -> AuctionatorItem | None:
    e = {_s(k): v for k, v in entry.items()} if isinstance(entry, dict) else {}
    item_id = _int(key.split(":")[1]) if key.startswith("gr:") else _int(key)
    if item_id is None:
        return None
    highs, lows, avail = _day_map(e.get("h")), _day_map(e.get("l")), _day_map(e.get("a"))
    days = set(highs) | set(lows) | set(avail)
    last = max(days) if days else None
    observed = None
    if last is not None:
        if scan_day is not None and last == scan_day and scan_time is not None:
            observed = scan_time
        else:  # seen during that day, time unknown: assume its start (conservative)
            d = day_date(last)
            observed = datetime(d.year, d.month, d.day).astimezone(timezone.utc)
    daily_low = {day_date(d): min(v for v in (lows.get(d), highs.get(d)) if v is not None)
                 for d in days if lows.get(d) is not None or highs.get(d) is not None}
    daily_high = {day_date(d): max(v for v in (lows.get(d), highs.get(d)) if v is not None)
                  for d in days if lows.get(d) is not None or highs.get(d) is not None}
    daily_qty = {day_date(d): q for d, q in avail.items()}
    return AuctionatorItem(key, item_id, _int(e.get("m")), avail.get(last) if last is not None else None,
                           day_date(last) if last is not None else None, observed, daily_low,
                           daily_high, daily_qty)


def load(path: Path, realm: str) -> AuctionatorData:
    try:
        raw = path.read_bytes()
        sv = parse_saved_variables(raw)
    except (OSError, LuaParseError) as e:
        raise AuctionatorError(f"cannot read {path.name}: {e}") from e

    file_time = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    saved = sv.get("AUCTIONATOR_SAVEDVARS") or {}
    scan_ts = _int(saved.get("TimeOfLastBrowseScan")) if isinstance(saved, dict) else None
    scan_time = datetime.fromtimestamp(scan_ts, tz=timezone.utc) if scan_ts else None
    scan_day = day_number(datetime.fromtimestamp(scan_ts).date()) if scan_ts else None

    db = sv.get("AUCTIONATOR_PRICE_DATABASE") or {}
    realms = [k for k in db if isinstance(k, str) and not k.startswith("__")]
    out = AuctionatorData(path, file_time, scan_time, realm, realms=realms)
    if realm in db:
        try:
            entries = _decode_realm(db[realm])
        except (cbor2.CBORDecodeError, ValueError) as e:
            raise AuctionatorError(f"price database for {realm} could not be decoded: {e}") from e
        for k, v in entries.items():
            key = _s(k)
            item = _make_item(key, v, scan_time, scan_day)
            if item is None:
                continue
            if key.startswith("gr:"):
                out.gear[key] = item
            elif not key.startswith("p:"):
                out.items[item.item_id] = item

    vendor = sv.get("AUCTIONATOR_VENDOR_PRICE_CACHE") or {}
    if isinstance(vendor, dict):
        for k, v in vendor.items():
            iid, price = _int(k), _int(v)
            if iid is not None and price is not None:
                out.vendor_prices[iid] = price

    history = sv.get("AUCTIONATOR_POSTING_HISTORY") or {}
    if isinstance(history, dict):
        for k, rows in history.items():
            key = _s(k)
            iid = _int(key.split(":")[1]) if key.startswith("gr:") else _int(key)
            for r in as_list(rows):
                if not isinstance(r, dict):
                    continue
                price, qty, t = _int(r.get("price")), _int(r.get("quantity")), _int(r.get("time"))
                if None in (price, qty, t):
                    continue
                out.postings.append(Posting(key, iid, price, qty, datetime.fromtimestamp(t, tz=timezone.utc)))
        out.postings.sort(key=lambda p: p.time, reverse=True)
    return out


class AuctionatorSource:
    """Caches the decoded file and reloads it only when WoW rewrites it."""

    def __init__(self):
        self.data: AuctionatorData | None = None
        self.error: str | None = None
        self._stamp: tuple | None = None

    def refresh(self, forever_folder: str, realm: str) -> bool:
        """Reload if the file changed. Returns True when new data was loaded."""
        if not forever_folder:
            self.error = "WoW Forever folder not set"
            return False
        files = find_saved_variables(Path(forever_folder))
        if not files:
            self.error = "Auctionator.lua not found (has Auctionator saved data yet? /reload once)"
            self.data = None
            return False
        f = files[0]
        st = f.stat()
        stamp = (str(f), st.st_mtime_ns, st.st_size, realm)
        if stamp == self._stamp:
            return False
        try:
            self.data = load(f, realm)
            self.error = None if self.data.items else f"no price data for '{realm}' (found: {', '.join(self.data.realms) or 'none'})"
        except AuctionatorError as e:
            self.error = str(e)
            self.data = None
        self._stamp = stamp
        log.info("Auctionator data loaded from %s: %s", f, self.error or f"{len(self.data.items)} items")
        return True


def apply_to_market(data, auc: AuctionatorData, *, now: datetime, max_age_hours: float) -> int:
    """Overlay the player's own scan on AHledger's price table.

    For each item where Auctionator saw a price more recently than AHledger's table
    (and within the freshness limit), the cheapest buyout and listed quantity come
    from Auctionator. Medians, history and sales/day stay AHledger's: Auctionator
    doesn't record sales. Vendor prices fill gaps. Returns the number of items updated."""
    from dataclasses import replace

    data.auctionator_scan = auc.full_scan_time
    for iid, v in auc.vendor_prices.items():
        data.vendor_prices.setdefault(iid, v)
    updated = 0
    for iid, snap in list(data.prices.items()):
        it = auc.items.get(iid)
        if it is None or it.observed_at is None or it.min_buyout is None:
            continue
        if it.observed_at <= snap.observed_at:
            continue
        if (now - it.observed_at).total_seconds() > max_age_hours * 3600:
            continue
        data.prices[iid] = replace(snap, min_buyout=it.min_buyout,
                                   quantity=it.quantity if it.quantity is not None else snap.quantity,
                                   observed_at=it.observed_at)
        data.price_source[iid] = "Auctionator"
        updated += 1
    return updated
