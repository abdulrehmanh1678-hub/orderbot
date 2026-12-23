"""Money as whole numbers of the smallest unit (cents, paisa), never as floats."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from orderbot.errors import ShopError

MAX_AMOUNT = 100_000_000
_PRICE = re.compile(r"\d{1,9}(?:[.,]\d+)?")


@dataclass(frozen=True)
class Currency:
    symbol: str = "$"
    decimals: int = 2

    def format(self, amount: int) -> str:
        sign, amount = ("-", -amount) if amount < 0 else ("", amount)
        whole, fraction = divmod(amount, 10**self.decimals)
        text = f"{whole:,}"
        if self.decimals:
            text += f".{fraction:0{self.decimals}d}"
        gap = " " if self.symbol[-1:].isalpha() else ""
        return f"{sign}{self.symbol}{gap}{text}"

    def plain(self, amount: int) -> str:
        """The number alone, for CSV files."""
        return str(Decimal(amount).scaleb(-self.decimals))

    def from_decimal(self, value: Decimal) -> int:
        """Convert exactly, and refuse anything that would need rounding."""
        minor = value.scaleb(self.decimals)
        if minor != minor.to_integral_value():
            places = f"{self.decimals} decimal places" if self.decimals else "whole numbers"
            raise ShopError(f"{value} is too precise. Prices use {places}.")
        if not 0 <= minor <= MAX_AMOUNT:
            raise ShopError(f"{value} is outside the range for a price.")
        return int(minor)

    def parse(self, text: str) -> int:
        """Read a price somebody typed, such as ``9.5``, ``$9.50`` or ``9,50``."""
        cleaned = text.strip().removeprefix(self.symbol).strip()
        if not _PRICE.fullmatch(cleaned):
            raise ShopError("That doesn't look like a price. Send a number, like 9.50.")
        if re.fullmatch(r"\d{1,3},\d{3}", cleaned):
            # "1,250" is a thousand to some people and one and a quarter to others.
            raise ShopError("Send the price without a thousands comma, like 1250.")
        return self.from_decimal(Decimal(cleaned.replace(",", ".")))


def percent_of(amount: int, basis_points: int) -> int:
    """``basis_points`` hundredths of a percent of ``amount``, with halves rounded up."""
    return (amount * basis_points + 5_000) // 10_000
