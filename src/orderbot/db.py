"""One SQLite file, opened once, with every change made inside an explicit transaction.

The bot is a single process and a transaction takes well under a millisecond, so plain
``sqlite3`` calls are used from the event loop. The rule that keeps this safe is that nothing
awaits the network while a transaction is open. ``transaction`` refuses to nest, so breaking
that rule fails loudly instead of mixing two people's changes.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MIGRATIONS = [
    """
    CREATE TABLE categories (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE
    ) STRICT;

    CREATE TABLE items (
        id INTEGER PRIMARY KEY,
        category_id INTEGER NOT NULL REFERENCES categories (id),
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        price INTEGER NOT NULL CHECK (price >= 0),
        available INTEGER NOT NULL DEFAULT 1 CHECK (available IN (0, 1)),
        stock INTEGER CHECK (stock >= 0),
        archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
    ) STRICT;

    CREATE TABLE hours (
        weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
        opens INTEGER NOT NULL CHECK (opens BETWEEN 0 AND 1439),
        closes INTEGER NOT NULL CHECK (closes > opens AND closes <= opens + 1440),
        PRIMARY KEY (weekday, opens)
    ) STRICT;

    CREATE TABLE days_off (day TEXT PRIMARY KEY) STRICT;

    CREATE TABLE flags (name TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;

    CREATE TABLE customers (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        username TEXT,
        phone TEXT,
        address TEXT
    ) STRICT;

    CREATE TABLE cart_lines (
        customer_id INTEGER NOT NULL REFERENCES customers (id),
        item_id INTEGER NOT NULL REFERENCES items (id),
        quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 50),
        PRIMARY KEY (customer_id, item_id)
    ) STRICT;

    CREATE TABLE drafts (
        customer_id INTEGER PRIMARY KEY REFERENCES customers (id),
        nonce TEXT NOT NULL,
        fulfilment TEXT CHECK (fulfilment IN ('pickup', 'delivery')),
        address TEXT,
        phone TEXT,
        timing TEXT CHECK (timing IN ('asap', 'slot')),
        due_at INTEGER,
        note TEXT
    ) STRICT;

    CREATE TABLE orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER NOT NULL REFERENCES customers (id),
        nonce TEXT NOT NULL,
        status TEXT NOT NULL,
        fulfilment TEXT NOT NULL CHECK (fulfilment IN ('pickup', 'delivery')),
        name TEXT NOT NULL,
        phone TEXT NOT NULL,
        address TEXT,
        note TEXT,
        asap INTEGER NOT NULL CHECK (asap IN (0, 1)),
        due_at INTEGER,
        subtotal INTEGER NOT NULL CHECK (subtotal >= 0),
        delivery_fee INTEGER NOT NULL CHECK (delivery_fee >= 0),
        tax INTEGER NOT NULL CHECK (tax >= 0),
        total INTEGER NOT NULL CHECK (total = subtotal + delivery_fee + tax),
        reason TEXT,
        placed_at INTEGER NOT NULL,
        completed_at INTEGER,
        reminded INTEGER NOT NULL DEFAULT 0,
        UNIQUE (customer_id, nonce),
        CHECK (fulfilment = 'pickup' OR address IS NOT NULL)
    ) STRICT;
    CREATE INDEX orders_by_status ON orders (status);
    CREATE INDEX orders_by_customer ON orders (customer_id);
    CREATE INDEX orders_by_completion ON orders (completed_at);

    CREATE TABLE order_items (
        order_id INTEGER NOT NULL REFERENCES orders (id),
        item_id INTEGER NOT NULL REFERENCES items (id),
        name TEXT NOT NULL,
        unit_price INTEGER NOT NULL CHECK (unit_price >= 0),
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        -- Whether these portions came out of a limited stock, and go back if it falls through.
        counted INTEGER NOT NULL CHECK (counted IN (0, 1)),
        PRIMARY KEY (order_id, item_id)
    ) STRICT;

    CREATE TABLE order_events (
        id INTEGER PRIMARY KEY,
        order_id INTEGER NOT NULL REFERENCES orders (id),
        status TEXT NOT NULL,
        actor_id INTEGER NOT NULL,
        at INTEGER NOT NULL
    ) STRICT;

    -- The message that shows an order to each owner, so that it can be kept up to date.
    CREATE TABLE cards (
        order_id INTEGER NOT NULL REFERENCES orders (id),
        chat_id INTEGER NOT NULL,
        message_id INTEGER NOT NULL,
        PRIMARY KEY (order_id, chat_id)
    ) STRICT;

    -- What the bot is waiting for each person to type.
    CREATE TABLE conversations (key TEXT PRIMARY KEY, state TEXT, data TEXT NOT NULL) STRICT;

    -- Updates already handled. Telegram sends an update again if the bot stops before
    -- confirming it, so the id is saved in the same transaction as the update's effects.
    CREATE TABLE handled_updates (update_id INTEGER PRIMARY KEY, at INTEGER NOT NULL) STRICT;

    -- Messages to send, saved in the same transaction as the change they report.
    CREATE TABLE outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        method TEXT NOT NULL,
        payload TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        due_at REAL NOT NULL DEFAULT 0
    ) STRICT;
    CREATE INDEX outbox_by_chat ON outbox (chat_id, id);
    """,
    """
    -- Questions about an item, such as its size, and the answers on offer. Carts and orders
    -- name options by id, so an id is never used again.
    CREATE TABLE option_groups (
        id INTEGER PRIMARY KEY,
        item_id INTEGER NOT NULL REFERENCES items (id),
        name TEXT NOT NULL,
        pick TEXT NOT NULL CHECK (pick IN ('one', 'any'))
    ) STRICT;
    CREATE INDEX option_groups_by_item ON option_groups (item_id);

    CREATE TABLE options (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER NOT NULL REFERENCES option_groups (id),
        position INTEGER NOT NULL,
        name TEXT NOT NULL,
        price INTEGER NOT NULL CHECK (price >= 0),
        UNIQUE (group_id, position)
    ) STRICT;

    -- An item can now stand in a cart or an order several times, once for each combination.
    ALTER TABLE cart_lines RENAME TO old_cart_lines;
    CREATE TABLE cart_lines (
        id INTEGER PRIMARY KEY,
        customer_id INTEGER NOT NULL REFERENCES customers (id),
        item_id INTEGER NOT NULL REFERENCES items (id),
        options TEXT NOT NULL DEFAULT '',
        quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 50),
        UNIQUE (customer_id, item_id, options)
    ) STRICT;
    INSERT INTO cart_lines (customer_id, item_id, quantity)
        SELECT customer_id, item_id, quantity FROM old_cart_lines ORDER BY rowid;
    DROP TABLE old_cart_lines;

    ALTER TABLE order_items RENAME TO old_order_items;
    CREATE TABLE order_items (
        id INTEGER PRIMARY KEY,
        order_id INTEGER NOT NULL REFERENCES orders (id),
        item_id INTEGER NOT NULL REFERENCES items (id),
        name TEXT NOT NULL,
        -- The ids, to order the same again, and the names as they were.
        options TEXT NOT NULL DEFAULT '',
        option_names TEXT NOT NULL DEFAULT '',
        unit_price INTEGER NOT NULL CHECK (unit_price >= 0),
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        -- Whether these portions came out of a limited stock, and go back if it falls through.
        counted INTEGER NOT NULL CHECK (counted IN (0, 1)),
        UNIQUE (order_id, item_id, options)
    ) STRICT;
    INSERT INTO order_items (order_id, item_id, name, unit_price, quantity, counted)
        SELECT order_id, item_id, name, unit_price, quantity, counted
        FROM old_order_items ORDER BY rowid;
    DROP TABLE old_order_items;
    """,
]


class Database:
    def __init__(self, path: Path | str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, isolation_level=None, timeout=10)
        self.connection.row_factory = sqlite3.Row
        # FULL makes a confirmed order survive a power cut, not only a crash of the bot.
        for pragma in ("journal_mode = WAL", "synchronous = FULL", "foreign_keys = ON"):
            self.connection.execute(f"PRAGMA {pragma}")
        self._migrate()

    def _migrate(self) -> None:
        version = self.connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError("This database was made by a newer version of orderbot.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            self.connection.executescript(
                f"BEGIN IMMEDIATE; {script} ; PRAGMA user_version = {number}; COMMIT;"
            )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self.connection.in_transaction:
            raise RuntimeError("A transaction is already open.")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")

    def execute(self, sql: str, *values: Any) -> sqlite3.Cursor:
        return self.connection.execute(sql, values)

    def all(self, sql: str, *values: Any) -> list[sqlite3.Row]:
        return self.connection.execute(sql, values).fetchall()

    def one(self, sql: str, *values: Any) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.connection.execute(sql, values).fetchone()
        return row

    def value(self, sql: str, *values: Any) -> Any:
        row = self.one(sql, *values)
        return None if row is None else row[0]

    def insert(self, sql: str, *values: Any) -> int:
        row_id = self.connection.execute(sql, values).lastrowid
        assert row_id is not None  # noqa: S101
        return row_id

    def backup(self, path: Path) -> None:
        """Copy the database safely, even while the bot is running."""
        copy = sqlite3.connect(path)
        try:
            self.connection.backup(copy)
        finally:
            copy.close()

    def close(self) -> None:
        self.connection.close()
