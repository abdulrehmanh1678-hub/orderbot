"""What an order costs."""

from __future__ import annotations

from dataclasses import dataclass

from orderbot.money import percent_of


@dataclass(frozen=True)
class PriceRules:
    tax_basis_points: int = 0
    delivery_fee: int = 0
    delivery_minimum: int = 0
    free_delivery_over: int | None = None


@dataclass(frozen=True)
class Totals:
    subtotal: int
    delivery_fee: int
    tax: int

    @property
    def total(self) -> int:
        return self.subtotal + self.delivery_fee + self.tax


def price_order(subtotal: int, *, delivery: bool, rules: PriceRules) -> Totals:
    """Tax is worked out once, on the food subtotal, so that line rounding can't add up."""
    fee = rules.delivery_fee if delivery else 0
    if rules.free_delivery_over is not None and subtotal >= rules.free_delivery_over:
        fee = 0
    return Totals(
        subtotal=subtotal,
        delivery_fee=fee,
        tax=percent_of(subtotal, rules.tax_basis_points),
    )
