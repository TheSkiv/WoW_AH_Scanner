"""Opportunity and rejection records produced by the strategies."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Kind(str, Enum):
    FLIP = "Flip"
    SMELTING = "Smelting"
    CRAFTING = "Crafting"


class Risk(str, Enum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"


@dataclass
class CalcLine:
    label: str
    copper: int
    guaranteed: bool  # True = follows from rules/prices; False = estimate
    note: str = ""


@dataclass
class ReagentLine:
    item_id: int
    name: str
    qty_per_craft: int
    total_qty: int
    unit_price: int
    total: int
    visible_supply: int | None


@dataclass
class Opportunity:
    kind: Kind
    key: str                       # stable id, e.g. "flip:12359" or "craft:3116"
    name: str
    item_id: int                   # item to buy (flip) or to sell (craft/smelt)
    buy_price: int                 # per unit bought (flip) / per craft reagent cost
    max_buy_price: int | None      # highest price still meeting the minimum ROI
    resale_price: int              # conservative, per output unit
    quantity: int                  # units to buy (flip) / crafts to perform
    output_units: int              # units that will be listed
    total_investment: int          # purchase cost + upfront deposit
    net_profit: int                # expected
    roi_bp: int                    # net profit / acquisition cost, basis points
    sales_per_day: float
    visible_supply: int
    hold_hours: float
    risk: Risk
    data_time: datetime
    lines: list[CalcLine] = field(default_factory=list)
    reagents: list[ReagentLine] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    recipe_known: bool | None = None
    url: str = ""

    @property
    def roi(self) -> float:
        return self.roi_bp / 10_000


@dataclass
class Rejection:
    kind: Kind
    key: str
    name: str
    reason: str
