"""What each customer has picked so far."""

from __future__ import annotations

from dataclasses import dataclass

from orderbot.db import Database
from orderbot.errors import ShopError
from orderbot.shop.catalog import Catalog, Item
from orderbot.shop.choices import Choices, Chosen, with_choices

MAX_QUANTITY = 20
MAX_LINES = 20
# The names in one order, so that the order still fits in a Telegram message with its address,
# note and totals. A message can hold 4,096 characters.
MAX_NAMES = 2600


@dataclass(frozen=True)
class CartLine:
    item: Item
    chosen: Chosen
    # The combination as it was picked. It differs from ``chosen`` when the owner changed the menu.
    options: str
    quantity: int
    # Why this line can't be ordered as it stands, if it can't.
    problem: str | None = None

    @property
    def name(self) -> str:
        return with_choices(self.item.name, self.chosen.names)

    @property
    def price(self) -> int:
        return self.item.price + self.chosen.price

    @property
    def total(self) -> int:
        return self.price * self.quantity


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


def _length(name: str) -> int:
    """The way Telegram counts: an emoji is two."""
    return len(name.encode("utf-16-le")) // 2


class Carts:
    def __init__(self, db: Database, catalog: Catalog, choices: Choices) -> None:
        self.db = db
        self.catalog = catalog
        self.choices = choices

    def get(self, customer_id: int) -> Cart:
        rows = self.db.all(
            "SELECT item_id, options, quantity FROM cart_lines WHERE customer_id = ? ORDER BY id",
            customer_id,
        )
        wanted: dict[int, int] = {}
        for row in rows:
            wanted[row["item_id"]] = wanted.get(row["item_id"], 0) + row["quantity"]
        lines = []
        for row in rows:
            item = self.catalog.item(row["item_id"])
            chosen = self.choices.choose(item.id, row["options"])
            problem = None
            if item.archived:
                problem = "no longer on the menu"
            elif not item.orderable:
                problem = "sold out"
            elif chosen.code != row["options"]:
                problem = "no longer offered like this"
            elif item.stock is not None and wanted[item.id] > item.stock:
                problem = f"only {item.stock} left"
            lines.append(CartLine(item, chosen, row["options"], row["quantity"], problem))
        return Cart(lines)

    def quantity(self, customer_id: int, item_id: int, options: str | None = None) -> int:
        """How many of an item there are, of one combination or of all of them."""
        return int(
            self.db.value(
                "SELECT coalesce(sum(quantity), 0) FROM cart_lines "
                "WHERE customer_id = ? AND item_id = ? AND options = coalesce(?, options)",
                customer_id,
                item_id,
                options,
            )
        )

    def most(self, customer_id: int, item: Item, options: str = "") -> int:
        """The largest quantity of this combination a customer can pick right now."""
        if not item.orderable:
            return 0
        if item.stock is None:
            return MAX_QUANTITY
        others = self.quantity(customer_id, item.id) - self.quantity(customer_id, item.id, options)
        return max(0, min(MAX_QUANTITY, item.stock - others))

    def set(self, customer_id: int, item_id: int, quantity: int, options: str = "") -> int:
        """Set a line to an exact quantity, so that doing it twice changes nothing.

        Taking food out always works, even for an item that has sold out since.
        """
        current = self.quantity(customer_id, item_id, options)
        if quantity > current:
            item = self.catalog.live_item(item_id)
            chosen = self.choices.exactly(item_id, options)
            if not item.orderable:
                raise ShopError(f"{item.name} is sold out.")
            if quantity > self.most(customer_id, item, options):
                if item.stock is not None and item.stock < MAX_QUANTITY:
                    raise ShopError(f"Only {item.stock} left of {item.name}.")
                raise ShopError(f"{MAX_QUANTITY} of one item is the most in one order.")
            if current == 0:
                self._check_room(customer_id, with_choices(item.name, chosen.names))
        if quantity <= 0:
            self.db.execute(
                "DELETE FROM cart_lines WHERE customer_id = ? AND item_id = ? AND options = ?",
                customer_id,
                item_id,
                options,
            )
            return 0
        self.db.execute(
            "INSERT INTO cart_lines (customer_id, item_id, options, quantity) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (customer_id, item_id, options) "
            "DO UPDATE SET quantity = excluded.quantity",
            customer_id,
            item_id,
            options,
            quantity,
        )
        return quantity

    def _check_room(self, customer_id: int, name: str) -> None:
        lines = self.get(customer_id).lines
        if len(lines) >= MAX_LINES:
            raise ShopError(f"{MAX_LINES} different items is the most in one order.")
        if sum(_length(line.name) for line in lines) + _length(name) > MAX_NAMES:
            raise ShopError("This order is full. Please place it and start another.")

    def clear(self, customer_id: int) -> None:
        self.db.execute("DELETE FROM cart_lines WHERE customer_id = ?", customer_id)
