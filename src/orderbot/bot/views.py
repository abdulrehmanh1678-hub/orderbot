"""Pieces shared by the customer's and the owner's screens."""

from __future__ import annotations

from collections.abc import Iterable
from html import escape

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from orderbot.shop.orders import Order, Status
from orderbot.shop.pricing import Totals
from orderbot.shop.shop import Shop

Row = list[InlineKeyboardButton]


def button(text: str, data: CallbackData) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data.pack())


def keyboard(*rows: Row) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def grid(buttons: Iterable[InlineKeyboardButton], width: int) -> list[Row]:
    every = list(buttons)
    return [every[start : start + width] for start in range(0, len(every), width)]


def food_text(shop: Shop, lines: Iterable[tuple[int, str, int]]) -> str:
    """Lines of an order: quantity, name and the line's total."""
    return "\n".join(
        f"{quantity} × {escape(name)}  {shop.money.format(total)}"
        for quantity, name, total in lines
    )


def totals_text(shop: Shop, totals: Totals, *, delivery: bool) -> str:
    money = shop.money.format
    parts = []
    if delivery or totals.tax:
        parts.append(f"Food: {money(totals.subtotal)}")
    if delivery:
        parts.append(f"Delivery: {money(totals.delivery_fee) if totals.delivery_fee else 'free'}")
    if totals.tax:
        parts.append(f"Tax: {money(totals.tax)}")
    parts.append(f"<b>Total: {money(totals.total)}</b>")
    return "\n".join(parts)


def order_food_text(shop: Shop, order: Order) -> str:
    return food_text(shop, ((line.quantity, line.name, line.total) for line in order.lines))


def order_time_text(shop: Shop, order: Order) -> str:
    """When the food is wanted or promised."""
    if order.due_at is None:
        return "as soon as possible"
    return shop.schedule.time_text(order.due_at, about=order.asap)


STATUS_WORDS = {
    Status.PLACED: "waiting for an answer",
    Status.ACCEPTED: "accepted",
    Status.PREPARING: "being prepared",
    Status.READY: "ready",
    Status.ON_THE_WAY: "on the way",
    Status.COMPLETED: "completed",
    Status.REJECTED: "turned down",
    Status.CANCELLED: "cancelled",
}
