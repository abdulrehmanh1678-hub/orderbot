from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orderbot.errors import ShopError
from orderbot.money import Currency, percent_of
from orderbot.shop.pricing import PriceRules, price_order

DOLLARS = Currency("$", 2)
RUPEES = Currency("Rs", 0)
DINARS = Currency("KD", 3)


@pytest.mark.parametrize(
    ("currency", "amount", "text"),
    [
        (DOLLARS, 0, "$0.00"),
        (DOLLARS, 5, "$0.05"),
        (DOLLARS, 123456789, "$1,234,567.89"),
        (DOLLARS, -250, "-$2.50"),
        (RUPEES, 1250, "Rs 1,250"),
        (DINARS, 1250, "KD 1.250"),
    ],
)
def test_format(currency: Currency, amount: int, text: str):
    assert currency.format(amount) == text


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("9.5", 950),
        ("$9.50", 950),
        (" 9,50 ", 950),
        ("0", 0),
        ("1250", 125000),
        ("$ 3", 300),
        ("٩.٥", 950),
    ],
)
def test_parse(text: str, amount: int):
    assert DOLLARS.parse(text) == amount


@pytest.mark.parametrize(
    "text", ["", "free", "-1", "9.505", "1,250", "1e5", "9.5.0", "99999999999", "1 000"]
)
def test_parse_refuses(text: str):
    with pytest.raises(ShopError):
        DOLLARS.parse(text)


def test_whole_currencies_have_no_fractions():
    assert RUPEES.parse("450") == 450
    with pytest.raises(ShopError, match="whole numbers"):
        RUPEES.parse("450.5")


@given(st.integers(0, 10**8))
def test_what_is_shown_can_be_typed_back(amount: int):
    assert DOLLARS.parse(DOLLARS.format(amount).replace(",", "")) == amount


@given(st.integers(0, 10**8), st.integers(0, 10_000))
def test_percent_matches_exact_arithmetic(amount: int, basis_points: int):
    exact = Decimal(amount) * basis_points / 10_000
    assert percent_of(amount, basis_points) == exact.quantize(Decimal(1), ROUND_HALF_UP)


def test_halves_round_up_where_floats_round_down():
    # 1.10 at 2.5% is 2.75 cents, and 2.50 at 1% is exactly 2.5 cents.
    assert percent_of(110, 250) == 3
    assert percent_of(250, 100) == 3
    assert round(250 * 0.01) == 2, "the built-in way gives the shop one cent less"


@pytest.mark.parametrize(
    ("subtotal", "delivery", "fee"),
    [(1500, True, 350), (3999, True, 350), (4000, True, 0), (1500, False, 0)],
)
def test_delivery_fee(subtotal: int, delivery: bool, fee: int):
    rules = PriceRules(tax_basis_points=825, delivery_fee=350, free_delivery_over=4000)
    totals = price_order(subtotal, delivery=delivery, rules=rules)
    assert totals.delivery_fee == fee
    assert totals.tax == percent_of(subtotal, 825), "the fee isn't taxed"
    assert totals.total == subtotal + fee + totals.tax
