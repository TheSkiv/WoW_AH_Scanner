"""Money helpers. All amounts are integer copper (10,000 copper = 1 gold)."""

from __future__ import annotations

COPPER_PER_SILVER = 100
COPPER_PER_GOLD = 10_000


def gold(g: int | float) -> int:
    """Convert a gold amount (as typed by the user) to integer copper."""
    return int(round(g * COPPER_PER_GOLD))


def ceil_div(a: int, b: int) -> int:
    """Integer ceiling division for non-negative a and positive b."""
    if b <= 0:
        raise ValueError("divisor must be positive")
    return -(-a // b)


def pct_of(amount: int, basis_points: int, *, round_up: bool) -> int:
    """amount x basis_points / 10,000, rounded up (costs) or down (income)."""
    if amount < 0:
        raise ValueError("amount must be non-negative")
    product = amount * basis_points
    return ceil_div(product, 10_000) if round_up else product // 10_000


def fmt(copper: int | None) -> str:
    """Format copper as '12g 34s 56c'. None -> 'n/a'."""
    if copper is None:
        return "n/a"
    sign = "-" if copper < 0 else ""
    c = abs(int(copper))
    g, rest = divmod(c, COPPER_PER_GOLD)
    s, c = divmod(rest, COPPER_PER_SILVER)
    parts = []
    if g:
        parts.append(f"{g}g")
    if s or (g and c):
        parts.append(f"{s}s")
    if c or not parts:
        parts.append(f"{c}c")
    return sign + " ".join(parts)
