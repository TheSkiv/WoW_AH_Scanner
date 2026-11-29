"""User-editable settings. Money in copper, rates in basis points (1% = 100 bp)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .money import gold

# Durations offered by the WoW Forever faction auction house, in hours,
# mapped to the deposit rate (basis points of the deposit basis per unit).
DEFAULT_DEPOSIT_RATES_BP = {2: 500, 8: 2000, 24: 6000}


@dataclass
class Settings:
    # Market
    market_id: str = "forever.pvp.alliance.eu"

    # Bankroll (copper)
    bankroll: int = gold(100)
    cash_reserve: int = gold(20)
    max_exposure_per_item: int = gold(20)

    # Filters
    min_roi_bp: int = 1500          # 15 %
    preferred_roi_bp: int = 2500    # 25 %
    min_sales_per_day_flip: float = 5.0
    min_sales_per_day_craft: float = 1.0  # finished bars / crafted items
    smelting_only: bool = True            # Mining recipes: only "Smelt ..." recipes
    max_supply_share_bp: int = 2000  # 20 % of visible supply
    max_hold_hours: float = 72.0     # reject if expected time to sell exceeds this
    max_data_age_hours: float = 3.0  # older market data is "stale" and never recommended

    # Auction house rules (WoW Forever faction house)
    ah_cut_bp: int = 500
    deposit_basis: str = "vendor"    # "vendor" (vendor sell price) or "listing" (buyout)
    deposit_rates_bp: dict[int, int] = field(default_factory=lambda: dict(DEFAULT_DEPOSIT_RATES_BP))
    min_deposit: int = 1             # copper per auction
    fixed_duration_hours: int | None = None  # None = pick the cheapest expected duration

    # Resale model
    undercut_bp: int = 100            # list 1 % below the conservative reference
    market_capture_bp: int = 2500     # share of daily market sales we expect to win
    max_reference_spread_bp: int = 5000  # reject when p75/p25 spread exceeds 50 % (erratic)

    # Professions
    blacksmithing_skill: int = 225
    mining_skill: int = 275
    known_recipes: list[int] = field(default_factory=list)  # spell IDs the user has learned
    only_known_recipes: bool = False
    excluded_keywords: list[str] = field(default_factory=lambda: ["Dark Iron"])

    # Strategies
    enable_flips: bool = True
    enable_smelting: bool = True
    enable_crafting: bool = True

    # Your own Auctionator scans (WoW Forever folder, e.g. E:\\Games\\World of Warcraft\\_forever_)
    use_auctionator: bool = True
    wow_folder: str = ""
    auctionator_realm: str = "PvP Alliance"

    # Scanning / notifications
    scan_interval_minutes: int = 60
    auto_update: bool = True
    notify_new_opportunities: bool = True
    api_key: str = ""

    @property
    def available_capital(self) -> int:
        return max(0, self.bankroll - self.cash_reserve)

    # --- persistence -------------------------------------------------------
    def to_json(self) -> str:
        d = asdict(self)
        d["deposit_rates_bp"] = {str(k): v for k, v in self.deposit_rates_bp.items()}
        return json.dumps(d, indent=2)

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        """Build settings from a saved file, tolerating files from older or newer
        versions: unknown keys are ignored, missing keys get defaults, and a value of
        the wrong type falls back to its default instead of discarding the file."""
        defaults = cls()
        clean = {}
        for f in fields(cls):
            if f.name not in d:
                continue
            v, default = d[f.name], getattr(defaults, f.name)
            try:
                if f.name == "deposit_rates_bp":
                    v = {int(k): int(x) for k, x in v.items()}
                elif isinstance(default, bool):
                    if not isinstance(v, bool):
                        continue
                elif isinstance(default, int) and default is not None:
                    v = int(v)
                elif isinstance(default, float):
                    v = float(v)
                elif isinstance(default, str):
                    v = str(v)
                elif isinstance(default, list):
                    v = list(v)
            except (TypeError, ValueError, AttributeError):
                continue
            clean[f.name] = v
        s = cls(**clean)
        try:
            s.validate()
        except ValueError:
            # keep everything else; reset only the bankroll trio that failed together
            s.bankroll, s.cash_reserve = defaults.bankroll, defaults.cash_reserve
            s.validate()
        return s

    @classmethod
    def load(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def save(self, path: Path) -> None:
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")

    def validate(self) -> None:
        if self.cash_reserve < 0 or self.bankroll < 0:
            raise ValueError("bankroll and reserve must be non-negative")
        if self.cash_reserve > self.bankroll:
            raise ValueError("cash reserve cannot exceed bankroll")
        if self.deposit_basis not in ("vendor", "listing"):
            raise ValueError("deposit_basis must be 'vendor' or 'listing'")
        if not self.deposit_rates_bp:
            raise ValueError("at least one auction duration is required")
        if not 0 <= self.max_supply_share_bp <= 10_000:
            raise ValueError("max supply share must be 0-100 %")
        if self.fixed_duration_hours is not None and self.fixed_duration_hours not in self.deposit_rates_bp:
            raise ValueError("fixed duration must be one of the configured durations")
