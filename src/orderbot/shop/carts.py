"""What each customer has picked so far."""

from __future__ import annotations

from dataclasses import dataclass

from orderbot.db import Database
from orderbot.errors import ShopError
from orderbot.shop.catalog import Catalog, Item

MAX_QUANTITY = 20
MAX_LINES = 20


@dataclass(frozen=True)
class CartLine:
    item: Item
    quantity: int

    @property
    def total(self) -> int:
        return self.item.price * self.quantity

    @property
    def problem(self) -> str | None:
        """Why this line can't be ordered as it stands, if it can't."""
        if self.item.archived:
            return "no longer on the menu"
        if not self.item.orderable:
            return "sold out"
        if self.item.stock is not None and self.quantity > self.item.stock:
            return f"only {self.item.stock} left"
        return None


@dataclass(frozen=True)
class Cart:
    lines: list[CartLine]

    @property
    def subtotal(self) -> int:
        return sum(line.total for line in self.lines)

    @property
    def count(self) -> int:
        return sum(line.quantity for line in self.lines)

    @property
    def problems(self) -> list[CartLine]:
        return [line for line in self.lines if line.problem]


def most_of(item: Item) -> int:
    """The largest quantity a customer can pick right now."""
    if not item.orderable:
        return 0
    return MAX_QUANTITY if item.stock is None else min(MAX_QUANTITY, item.stock)


class Carts:
    def __init__(self, db: Database, catalog: Catalog) -> None:
        self.db = db
        self.catalog = catalog

    def get(self, customer_id: int) -> Cart:
        rows = self.db.all(
            "SELECT item_id, quantity FROM cart_lines WHERE customer_id = ? ORDER BY rowid",
            customer_id,
        )
        return Cart([CartLine(self.catalog.item(row["item_id"]), row["quantity"]) for row in rows])

    def quantity(self, customer_id: int, item_id: int) -> int:
        return int(
            self.db.value(
                "SELECT quantity FROM cart_lines WHERE customer_id = ? AND item_id = ?",
                customer_id,
                item_id,
            )
            or 0
        )

    def set(self, customer_id: int, item_id: int, quantity: int) -> int:
        """Set a line to an exact quantity, so that doing it twice changes nothing.

        Taking food out always works, even for an item that has sold out since.
        """
        current = self.quantity(customer_id, item_id)
        if quantity > current:
            item = self.catalog.live_item(item_id)
            most = most_of(item)
            if most == 0:
                raise ShopError(f"{item.name} is sold out.")
            if quantity > most:
                if item.stock is not None and item.stock < MAX_QUANTITY:
                    raise ShopError(f"Only {item.stock} left of {item.name}.")
                raise ShopError(f"{MAX_QUANTITY} of one item is the most in one order.")
            lines = self.db.value(
                "SELECT count(*) FROM cart_lines WHERE customer_id = ?", customer_id
            )
            if current == 0 and lines >= MAX_LINES:
                raise ShopError(f"{MAX_LINES} different items is the most in one order.")
        if quantity <= 0:
            self.db.execute(
                "DELETE FROM cart_lines WHERE customer_id = ? AND item_id = ?",
                customer_id,
                item_id,
            )
            return 0
        self.db.execute(
            "INSERT INTO cart_lines (customer_id, item_id, quantity) VALUES (?, ?, ?) "
            "ON CONFLICT (customer_id, item_id) DO UPDATE SET quantity = excluded.quantity",
            customer_id,
            item_id,
            quantity,
        )
        return quantity

    def clear(self, customer_id: int) -> None:
        self.db.execute("DELETE FROM cart_lines WHERE customer_id = ?", customer_id)
