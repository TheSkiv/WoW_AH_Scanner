"""Market data models, independent of the API's JSON layout."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class PriceSnapshot:
    """One item's current market state (from the AHledger price table)."""

    item_id: int
    median: int | None          # median of the newest scan (copper)
    min_buyout: int | None      # cheapest listing (copper)
    quantity: int | None        # units listed
    median_7d: int | None
    median_30d: int | None
    low_30d: int | None
    high_30d: int | None
    sales_per_day: float | None  # estimated units sold per day
    observed_at: datetime        # scan time of the table


@dataclass(frozen=True)
class SeriesPoint:
    t: datetime
    min: int | None
    median: int | None
    p25: int | None
    p75: int | None
    quantity: int | None


@dataclass(frozen=True)
class PriceHistory:
    """Per-item history from /v1/prices/{market}/{item}."""

    item_id: int
    name: str
    observed_at: datetime | None
    min_buyout: int | None
    median: int | None
    quantity: int | None
    median_7d: int | None
    sales_per_day: float | None
    series: tuple[SeriesPoint, ...] = ()


@dataclass(frozen=True)
class Reagent:
    item_id: int
    name: str
    qty: int


@dataclass(frozen=True)
class Recipe:
    spell_id: int
    name: str
    profession: str
    skill_required: int
    acquisition: str
    result_id: int
    result_name: str
    qty_min: int
    qty_max: int
    reagents: tuple[Reagent, ...]


@dataclass(frozen=True)
class Deal:
    """Candidate from /v1/deals. Only used to pick items to examine."""

    item_id: int
    name: str
    min_buyout: int
    median: int
    reference_median: int
    quantity: int
    sales_per_day: float | None
    observed_at: datetime | None


@dataclass(frozen=True)
class Signal:
    item_id: int
    name: str
    firing_now: bool
    falling_now: bool
    tested: bool
    hit_rate: float | None
    median: int | None
    base: float | None
    listed: int | None
    per_day: float | None


@dataclass
class MarketData:
    """Everything one scan gathered. Missing parts stay None/empty."""

    fetched_at: datetime
    prices: dict[int, PriceSnapshot] = field(default_factory=dict)
    prices_as_of: datetime | None = None
    names: dict[int, str] = field(default_factory=dict)
    vendor_prices: dict[int, int] = field(default_factory=dict)
    urls: dict[int, str] = field(default_factory=dict)              # AHledger item pages
    history: dict[int, PriceHistory] = field(default_factory=dict)
    deals: list[Deal] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    recipes: dict[str, list[Recipe]] = field(default_factory=dict)  # profession -> recipes
    errors: dict[str, str] = field(default_factory=dict)            # source -> error text
    # Result item ids picked for a detailed look by the scanner's first pass, with the
    # reason others were skipped. None = examine everything (tests, offline use).
    examined: set[int] | None = None
    skipped_reason: dict[int, str] = field(default_factory=dict)
    # Where each item's current cheapest price came from ("AHledger" or "Auctionator").
    price_source: dict[int, str] = field(default_factory=dict)
    base_prices: dict[int, PriceSnapshot] = field(default_factory=dict)  # AHledger only
    auctionator_scan: datetime | None = None
