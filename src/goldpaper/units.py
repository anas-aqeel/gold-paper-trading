"""Gold units and the world-implied price, in Decimal and never rounded here: the price check and the model's
conversion tools use the same code."""

from __future__ import annotations

from decimal import Decimal

from goldpaper.contracts import dec

GRAMS = {"tola": Decimal("11.6638038"), "gram": Decimal("1"), "10g": Decimal("10"),
         "troy_ounce": Decimal("31.1034768"), "kg": Decimal("1000")}
KINDS = ("amount", "price_per_unit")


def convert_units(value: Decimal | str, from_unit: str, to_unit: str, kind: str) -> Decimal:
    """An amount of gold (kind 'amount') or a price per unit ('price_per_unit') in another unit."""
    if unknown := [u for u in (from_unit, to_unit) if u not in GRAMS]:
        raise ValueError(f"Unknown unit {unknown[0]!r}; use one of {', '.join(GRAMS)}.")
    if kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}; use 'amount' or 'price_per_unit'.")
    a, b = GRAMS[from_unit], GRAMS[to_unit]
    return dec(value) * a / b if kind == "amount" else dec(value) * b / a   # multiply first: exact where it can be


def fx_mid(buy: Decimal | str, sell: Decimal | str) -> Decimal:
    """The open-market dollar's mid rate."""
    return (dec(buy) + dec(sell)) / 2


def parity(world_usd_oz: Decimal | str, usd_pkr: Decimal | str) -> Decimal:
    """The world-implied price in rupees a tola: world $/oz in $/tola (× 0.375 exactly) × the dollar."""
    return convert_units(world_usd_oz, "troy_ounce", "tola", "price_per_unit") * dec(usd_pkr)
