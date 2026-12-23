"""The menu: categories and items."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from orderbot.db import Database
from orderbot.errors import ShopError
from orderbot.money import Currency

MAX_NAME = 60
MAX_DESCRIPTION = 300
MAX_STOCK = 9999
MAX_CATEGORIES = 30
MAX_ITEMS_IN_CATEGORY = 40


@dataclass(frozen=True)
class Category:
    id: int
    name: str


@dataclass(frozen=True)
class Item:
    id: int
    category_id: int
    name: str
    description: str
    price: int
    available: bool
    stock: int | None
    archived: bool

    @property
    def orderable(self) -> bool:
        return not self.archived and self.available and self.stock != 0


def _item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"],
        category_id=row["category_id"],
        name=row["name"],
        description=row["description"],
        price=row["price"],
        available=bool(row["available"]),
        stock=row["stock"],
        archived=bool(row["archived"]),
    )


def _one_line(text: str, limit: int, what: str) -> str:
    text = " ".join(text.split())
    if not text:
        raise ShopError(f"The {what} can't be empty.")
    if len(text) > limit:
        raise ShopError(f"The {what} can be {limit} characters at most. That was {len(text)}.")
    return text


class Catalog:
    def __init__(self, db: Database, currency: Currency) -> None:
        self.db = db
        self.currency = currency

    def categories(self) -> list[Category]:
        rows = self.db.all("SELECT id, name FROM categories ORDER BY id")
        return [Category(row["id"], row["name"]) for row in rows]

    def category(self, category_id: int) -> Category:
        row = self.db.one("SELECT id, name FROM categories WHERE id = ?", category_id)
        if row is None:
            raise ShopError("That part of the menu is gone.")
        return Category(row["id"], row["name"])

    def items(self, category_id: int) -> list[Item]:
        rows = self.db.all(
            "SELECT * FROM items WHERE category_id = ? AND NOT archived ORDER BY id", category_id
        )
        return [_item(row) for row in rows]

    def item(self, item_id: int) -> Item:
        """An item by id, archived ones too, since carts and old orders can still name them."""
        row = self.db.one("SELECT * FROM items WHERE id = ?", item_id)
        if row is None:
            raise ShopError("That item is no longer on the menu.")
        return _item(row)

    def live_item(self, item_id: int) -> Item:
        item = self.item(item_id)
        if item.archived:
            raise ShopError(f"{item.name} is no longer on the menu.")
        return item

    # Changes by the owner

    def add_category(self, name: str) -> Category:
        name = _one_line(name, MAX_NAME, "name")
        if len(self.categories()) >= MAX_CATEGORIES:
            raise ShopError(f"The menu can have {MAX_CATEGORIES} sections at most.")
        try:
            category_id = self.db.insert("INSERT INTO categories (name) VALUES (?)", name)
        except sqlite3.IntegrityError as error:
            raise ShopError(f"There is already a section called {name}.") from error
        return Category(category_id, name)

    def rename_category(self, category_id: int, name: str) -> None:
        name = _one_line(name, MAX_NAME, "name")
        try:
            self.db.execute("UPDATE categories SET name = ? WHERE id = ?", name, category_id)
        except sqlite3.IntegrityError as error:
            raise ShopError(f"There is already a section called {name}.") from error

    def remove_category(self, category_id: int) -> None:
        if self.items(category_id):
            raise ShopError("Remove its items first. This section isn't empty.")
        if self.db.value("SELECT count(*) FROM items WHERE category_id = ?", category_id):
            # Old orders point at its archived items, so keep them under another section.
            other = self.db.value(
                "SELECT id FROM categories WHERE id != ? ORDER BY id LIMIT 1", category_id
            )
            if other is None:
                raise ShopError("The menu needs at least one section.")
            self.db.execute(
                "UPDATE items SET category_id = ? WHERE category_id = ?", other, category_id
            )
        self.db.execute("DELETE FROM categories WHERE id = ?", category_id)

    def add_item(
        self,
        category_id: int,
        name: str,
        price: int,
        description: str = "",
        stock: int | None = None,
    ) -> Item:
        self.category(category_id)
        if len(self.items(category_id)) >= MAX_ITEMS_IN_CATEGORY:
            raise ShopError(f"A section can have {MAX_ITEMS_IN_CATEGORY} items at most.")
        item_id = self.db.insert(
            "INSERT INTO items (category_id, name, price, description, stock) "
            "VALUES (?, ?, ?, ?, ?)",
            category_id,
            self.check_name(name),
            price,
            description,
            stock,
        )
        return self.item(item_id)

    def check_name(self, name: str) -> str:
        return _one_line(name, MAX_NAME, "name")

    def rename_item(self, item_id: int, name: str) -> None:
        self.db.execute("UPDATE items SET name = ? WHERE id = ?", self.check_name(name), item_id)

    def describe_item(self, item_id: int, description: str) -> None:
        description = _one_line(description, MAX_DESCRIPTION, "description")
        self.db.execute("UPDATE items SET description = ? WHERE id = ?", description, item_id)

    def set_price(self, item_id: int, price: int) -> None:
        self.db.execute("UPDATE items SET price = ? WHERE id = ?", price, item_id)

    def set_available(self, item_id: int, available: bool) -> None:
        self.db.execute("UPDATE items SET available = ? WHERE id = ?", int(available), item_id)

    def set_stock(self, item_id: int, text: str) -> None:
        text = text.strip().lower()
        if text in {"no limit", "none", "unlimited"}:
            stock = None
        elif text.isdecimal() and int(text) <= MAX_STOCK:
            stock = int(text)
        else:
            raise ShopError("Send how many portions are left, like 12, or the words no limit.")
        self.db.execute("UPDATE items SET stock = ? WHERE id = ?", stock, item_id)

    def archive_item(self, item_id: int) -> None:
        self.db.execute("UPDATE items SET archived = 1 WHERE id = ?", item_id)
