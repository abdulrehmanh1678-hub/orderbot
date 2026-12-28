"""Sizes, extras and other choices that go with an item.

A chosen combination travels through the bot as text such as ``3.7.12``: the ids of the options,
in order. That is short enough for a button, and the same choice always looks the same.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from orderbot.db import Database
from orderbot.errors import ShopError
from orderbot.money import Currency

MAX_GROUPS = 3
MAX_OPTIONS = 10
MAX_OPTION_NAME = 24
# Together with the rest of a button's data this stays below Telegram's 64 bytes.
MAX_CHOSEN = 6
PICK_ONE = "one"
PICK_ANY = "any"
EXTRAS = "Extras"


@dataclass(frozen=True)
class Option:
    id: int
    group_id: int
    name: str
    price: int


@dataclass(frozen=True)
class Group:
    """One question about an item. ``pick`` says whether it takes one answer or any number."""

    id: int
    item_id: int
    name: str
    pick: str
    options: list[Option]


@dataclass(frozen=True)
class Chosen:
    """What somebody picked, checked against what is on offer now."""

    options: list[Option]

    @property
    def code(self) -> str:
        return ".".join(str(option.id) for option in self.options)

    @property
    def names(self) -> str:
        return ", ".join(option.name for option in self.options)

    @property
    def price(self) -> int:
        return sum(option.price for option in self.options)


def with_choices(name: str, names: str) -> str:
    return f"{name} ({names})" if names else name


def parse_options(text: str, currency: Currency) -> list[tuple[str, int]]:
    """Read one option on each line, with a plus and a price after those that cost more."""
    options: list[tuple[str, int]] = []
    for line in text.splitlines():
        name, plus, price = line.rpartition("+") if "+" in line else (line, "", "")
        name = " ".join(name.split())
        if not name and not plus:
            continue
        if not 1 <= len(name) <= MAX_OPTION_NAME:
            raise ShopError(f"Each choice needs a name of up to {MAX_OPTION_NAME} characters.")
        if name.casefold() in {other.casefold() for other, _ in options}:
            raise ShopError(f"{name} is there twice.")
        options.append((name, currency.parse(price) if plus else 0))
    if not options:
        raise ShopError("Send at least one choice.")
    if len(options) > MAX_OPTIONS:
        raise ShopError(f"{MAX_OPTIONS} choices is the most.")
    return options


class Choices:
    def __init__(self, db: Database) -> None:
        self.db = db

    def groups(self, item_id: int) -> list[Group]:
        rows = self.db.all(
            "SELECT * FROM option_groups WHERE item_id = ? ORDER BY pick = 'any', id", item_id
        )
        return [self._group(row) for row in rows]

    def group(self, group_id: int) -> Group:
        row = self.db.one("SELECT * FROM option_groups WHERE id = ?", group_id)
        if row is None:
            raise ShopError("That choice is gone.")
        return self._group(row)

    def _group(self, row: sqlite3.Row) -> Group:
        options = self.db.all(
            "SELECT * FROM options WHERE group_id = ? ORDER BY position", row["id"]
        )
        return Group(
            id=row["id"],
            item_id=row["item_id"],
            name=row["name"],
            pick=row["pick"],
            options=[Option(o["id"], o["group_id"], o["name"], o["price"]) for o in options],
        )

    def choose(self, item_id: int, code: str = "") -> Chosen:
        """The nearest combination that is really on offer.

        Every "pick one" question has an answer, the first option when nothing else was picked.
        Options that are gone are left out, so compare ``code`` to see whether anything changed.
        """
        wanted = {int(part) for part in re.findall(r"\d+", code)}
        options: list[Option] = []
        for group in self.groups(item_id):
            picked = [option for option in group.options if option.id in wanted]
            if group.pick == PICK_ONE:
                picked = picked[:1] or group.options[:1]
            options += picked
        return Chosen(options[:MAX_CHOSEN])

    def exactly(self, item_id: int, code: str) -> Chosen:
        """A combination somebody agreed to. It has to be on offer just like that."""
        chosen = self.choose(item_id, code)
        if chosen.code != code:
            raise ShopError("The choices for this have changed. Please pick again.")
        return chosen

    def toggled(self, group: Group, chosen: Chosen, option: Option) -> str:
        """The combination a tap on ``option`` leads to."""
        ids = [other.id for other in chosen.options]
        if group.pick == PICK_ONE:
            ids = [other.id for other in chosen.options if other.group_id != group.id]
            ids.append(option.id)
        elif option.id in ids:
            ids.remove(option.id)
        else:
            ids.append(option.id)
        return ".".join(map(str, ids))

    # Changes by the owner

    def check_name(self, item_id: int, name: str) -> str:
        name = " ".join(name.split())
        if not 1 <= len(name) <= MAX_OPTION_NAME:
            raise ShopError(f"The name can be up to {MAX_OPTION_NAME} characters.")
        if name.casefold() in {group.name.casefold() for group in self.groups(item_id)}:
            raise ShopError(f"There is already a choice called {name}.")
        return name

    def add(self, item_id: int, name: str, pick: str, options: list[tuple[str, int]]) -> Group:
        name = self.check_name(item_id, name)
        if len(self.groups(item_id)) >= MAX_GROUPS:
            raise ShopError(f"An item can have {MAX_GROUPS} choices at most.")
        group_id = self.db.insert(
            "INSERT INTO option_groups (item_id, name, pick) VALUES (?, ?, ?)", item_id, name, pick
        )
        self.set_options(group_id, options)
        return self.group(group_id)

    def set_options(self, group_id: int, options: list[tuple[str, int]]) -> None:
        """Replace the options. Those that keep their name stay the same option, also in carts."""
        group = self.group(group_id)
        if group.pick == PICK_ONE and len(options) < 2:
            raise ShopError("Send at least two, so that there is something to choose.")
        old = {option.name.casefold(): option.id for option in group.options}
        self.db.execute("UPDATE options SET position = -id WHERE group_id = ?", group_id)
        for position, (name, price) in enumerate(options):
            known = old.pop(name.casefold(), None)
            if known is None:
                self.db.execute(
                    "INSERT INTO options (group_id, position, name, price) VALUES (?, ?, ?, ?)",
                    group_id,
                    position,
                    name,
                    price,
                )
            else:
                self.db.execute(
                    "UPDATE options SET position = ?, name = ?, price = ? WHERE id = ?",
                    position,
                    name,
                    price,
                    known,
                )
        for gone in old.values():
            self.db.execute("DELETE FROM options WHERE id = ?", gone)

    def remove(self, group_id: int) -> None:
        self.db.execute("DELETE FROM options WHERE group_id = ?", group_id)
        self.db.execute("DELETE FROM option_groups WHERE id = ?", group_id)
