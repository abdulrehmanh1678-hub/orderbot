"""Placed orders and the stages they go through."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import StrEnum

from orderbot.clock import Clock
from orderbot.db import Database
from orderbot.errors import ShopError
from orderbot.shop.carts import Carts
from orderbot.shop.choices import with_choices
from orderbot.shop.pricing import Totals


class Status(StrEnum):
    PLACED = "placed"
    ACCEPTED = "accepted"
    PREPARING = "preparing"
    READY = "ready"
    ON_THE_WAY = "on_the_way"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"

    @property
    def finished(self) -> bool:
        return self in {Status.COMPLETED, Status.REJECTED, Status.CANCELLED}


# Who turned an order down when no person did, and what the customer reads.
NOBODY = 0
UNANSWERED = "Nobody could answer it in time."
OPEN = [status for status in Status if not status.finished]


@dataclass(frozen=True)
class OrderLine:
    item_id: int
    item_name: str
    options: str
    option_names: str
    unit_price: int
    quantity: int

    @property
    def name(self) -> str:
        return with_choices(self.item_name, self.option_names)

    @property
    def total(self) -> int:
        return self.unit_price * self.quantity


@dataclass(frozen=True)
class Order:
    id: int
    customer_id: int
    status: Status
    fulfilment: str
    name: str
    phone: str
    address: str | None
    note: str | None
    asap: bool
    due_at: int | None
    totals: Totals
    reason: str | None
    placed_at: int
    completed_at: int | None
    lines: list[OrderLine]

    @property
    def delivery(self) -> bool:
        return self.fulfilment == "delivery"

    @property
    def next_status(self) -> Status | None:
        """The stage that comes after this one when all goes well."""
        steps = [Status.PLACED, Status.ACCEPTED, Status.PREPARING, Status.READY]
        if self.delivery:
            steps.append(Status.ON_THE_WAY)
        steps.append(Status.COMPLETED)
        if self.status not in steps or self.status is Status.COMPLETED:
            return None
        return steps[steps.index(self.status) + 1]

    def can_become(self, target: Status) -> bool:
        if target is Status.REJECTED:
            return self.status is Status.PLACED
        if target is Status.CANCELLED:
            return not self.status.finished
        return target is self.next_status


class AlreadyDone(ShopError):
    """The order is already in the stage that was asked for, so there is nothing to change."""


class Orders:
    def __init__(self, db: Database, clock: Clock, carts: Carts) -> None:
        self.db = db
        self.clock = clock
        self.carts = carts

    def _order(self, row: sqlite3.Row) -> Order:
        lines = self.db.all("SELECT * FROM order_items WHERE order_id = ? ORDER BY id", row["id"])
        return Order(
            id=row["id"],
            customer_id=row["customer_id"],
            status=Status(row["status"]),
            fulfilment=row["fulfilment"],
            name=row["name"],
            phone=row["phone"],
            address=row["address"],
            note=row["note"],
            asap=bool(row["asap"]),
            due_at=row["due_at"],
            totals=Totals(row["subtotal"], row["delivery_fee"], row["tax"]),
            reason=row["reason"],
            placed_at=row["placed_at"],
            completed_at=row["completed_at"],
            lines=[
                OrderLine(
                    line["item_id"],
                    line["name"],
                    line["options"],
                    line["option_names"],
                    line["unit_price"],
                    line["quantity"],
                )
                for line in lines
            ],
        )

    def get(self, order_id: int) -> Order:
        row = self.db.one("SELECT * FROM orders WHERE id = ?", order_id)
        if row is None:
            raise ShopError("There is no order with that number.")
        return self._order(row)

    def get_own(self, order_id: int, customer_id: int) -> Order:
        """An order, but only for the customer who placed it."""
        row = self.db.one(
            "SELECT * FROM orders WHERE id = ? AND customer_id = ?", order_id, customer_id
        )
        if row is None:
            raise ShopError("There is no order with that number.")
        return self._order(row)

    def by_nonce(self, customer_id: int, nonce: str) -> Order | None:
        row = self.db.one(
            "SELECT * FROM orders WHERE customer_id = ? AND nonce = ?", customer_id, nonce
        )
        return None if row is None else self._order(row)

    def recent(self, customer_id: int, limit: int = 8) -> list[Order]:
        rows = self.db.all(
            "SELECT * FROM orders WHERE customer_id = ? ORDER BY id DESC LIMIT ?",
            customer_id,
            limit,
        )
        return [self._order(row) for row in rows]

    def open(self) -> list[Order]:
        marks = ", ".join("?" * len(OPEN))
        rows = self.db.all(
            f"SELECT * FROM orders WHERE status IN ({marks}) "  # noqa: S608
            "ORDER BY coalesce(due_at, placed_at), id",
            *OPEN,
        )
        return [self._order(row) for row in rows]

    def waiting(self, customer_id: int) -> int:
        return int(
            self.db.value(
                "SELECT count(*) FROM orders WHERE customer_id = ? AND status = 'placed'",
                customer_id,
            )
        )

    def move(
        self,
        order_id: int,
        target: Status,
        *,
        actor_id: int,
        reason: str | None = None,
        ready_in_minutes: int | None = None,
    ) -> Order:
        """Take an order to its next stage, once.

        A second tap on the same button finds the order already there and raises
        ``AlreadyDone``. A tap on an old message that no longer fits raises ``ShopError``.
        """
        order = self.get(order_id)
        if order.status is target:
            raise AlreadyDone(f"Order #{order.id} is already {target.replace('_', ' ')}.")
        if not order.can_become(target):
            raise ShopError(
                f"Order #{order.id} is {order.status.replace('_', ' ')} now, "
                "so that can't be done any more."
            )
        now = self.clock.timestamp()
        due_at = order.due_at
        if target is Status.ACCEPTED and order.asap:
            due_at = None if ready_in_minutes is None else now + ready_in_minutes * 60
        self.db.execute(
            "UPDATE orders SET status = ?, reason = ?, due_at = ?, completed_at = ? WHERE id = ?",
            target,
            reason,
            due_at,
            now if target is Status.COMPLETED else None,
            order.id,
        )
        self.log(order.id, target, actor_id)
        if target in {Status.REJECTED, Status.CANCELLED}:
            # An item whose limit was lifted since stays without one: NULL plus a number is NULL.
            self.db.execute(
                "UPDATE items SET stock = stock + taken.quantity FROM "
                "(SELECT item_id, sum(quantity) AS quantity FROM order_items "
                "WHERE order_id = ? AND counted GROUP BY item_id) AS taken "
                "WHERE items.id = taken.item_id",
                order.id,
            )
        return self.get(order.id)

    def expect_at(self, order_id: int, due_at: int, *, actor_id: int) -> Order:
        """Give an order in the making another time, once."""
        order = self.get(order_id)
        if order.status not in {Status.ACCEPTED, Status.PREPARING}:
            raise ShopError(f"Order #{order.id} is {order.status.replace('_', ' ')} now.")
        if order.due_at == due_at:
            raise AlreadyDone(f"Order #{order.id} already has that time.")
        if due_at <= self.clock.timestamp():
            raise ShopError("That time has passed. Please pick another.")
        self.db.execute("UPDATE orders SET due_at = ? WHERE id = ?", due_at, order.id)
        self.log(order.id, order.status, actor_id)
        return self.get(order.id)

    def log(self, order_id: int, status: Status, actor_id: int) -> None:
        self.db.execute(
            "INSERT INTO order_events (order_id, status, actor_id, at) VALUES (?, ?, ?, ?)",
            order_id,
            status,
            actor_id,
            self.clock.timestamp(),
        )

    def order_again(self, order: Order) -> list[str]:
        """Fill the cart from an old order at today's prices. Returns what couldn't be added."""
        missing = []
        customer, carts = order.customer_id, self.carts
        for line in order.lines:
            have = carts.quantity(customer, line.item_id, line.options)
            most = carts.most(customer, carts.catalog.item(line.item_id), line.options)
            wanted = max(have, line.quantity)
            if min(wanted, most) < wanted:
                missing.append(line.name)
            if have < min(wanted, most):
                try:
                    carts.set(customer, line.item_id, min(wanted, most), line.options)
                except ShopError:
                    missing.append(line.name)
        return list(dict.fromkeys(missing))

    def due_for_reminder(self, after_minutes: int) -> list[Order]:
        """New orders nobody has answered: after a while, then each time after twice as long."""
        if after_minutes <= 0:
            return []
        now = self.clock.timestamp()
        rows = self.db.all(
            "SELECT * FROM orders WHERE status = 'placed' AND placed_at + ? * (1 << reminded) <= ?",
            after_minutes * 60,
            now,
        )
        for row in rows:
            waited = (now - row["placed_at"]) // (after_minutes * 60)
            self.db.execute(
                "UPDATE orders SET reminded = ? WHERE id = ?", waited.bit_length(), row["id"]
            )
        return [self._order(row) for row in rows]

    def give_up_on(self, after_minutes: int) -> list[Order]:
        """Turn down the new orders nobody has answered in time, and return them.

        An order for a chosen time can wait until that time comes, since a shop may only see it
        when it opens.
        """
        if after_minutes <= 0:
            return []
        now = self.clock.timestamp()
        rows = self.db.all(
            "SELECT id FROM orders WHERE status = 'placed' AND "
            "CASE WHEN asap THEN placed_at + ? ELSE due_at END <= ?",
            after_minutes * 60,
            now,
        )
        return [
            self.move(row["id"], Status.REJECTED, actor_id=NOBODY, reason=UNANSWERED)
            for row in rows
        ]
