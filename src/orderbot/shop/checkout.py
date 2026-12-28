"""Turning a cart into an order, one question at a time."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import astuple, dataclass
from enum import StrEnum
from typing import Any

from orderbot.clock import Clock
from orderbot.db import Database
from orderbot.errors import ShopError
from orderbot.money import Currency
from orderbot.shop.carts import Cart, Carts
from orderbot.shop.customers import Customers
from orderbot.shop.hours import Schedule
from orderbot.shop.orders import Order, Orders, Status
from orderbot.shop.pricing import PriceRules, Totals, price_order

MAX_NOTE = 200
MAX_WAITING_ORDERS = 3


class Step(StrEnum):
    FULFILMENT = "fulfilment"
    ADDRESS = "address"
    TIME = "time"
    PHONE = "phone"
    REVIEW = "review"


@dataclass(frozen=True)
class Draft:
    nonce: str
    fulfilment: str | None
    address: str | None
    phone: str | None
    timing: str | None
    due_at: int | None
    note: str | None

    @property
    def delivery(self) -> bool:
        return self.fulfilment == "delivery"


@dataclass(frozen=True)
class Quote:
    """The order as it would be placed right now."""

    draft: Draft
    cart: Cart
    totals: Totals
    step: Step

    @property
    def fingerprint(self) -> str:
        """Changes when anything the customer agreed to changes: food, price, place or time."""
        agreed = [
            [
                [line.item.id, line.chosen.code, line.name, line.price, line.quantity]
                for line in self.cart.lines
            ],
            astuple(self.draft),
            astuple(self.totals),
        ]
        return hashlib.sha256(json.dumps(agreed).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Placed:
    order: Order
    is_new: bool


class QuoteChanged(ShopError):
    """What the customer saw is out of date. They need to look again before confirming."""


class Checkout:
    def __init__(
        self,
        db: Database,
        clock: Clock,
        *,
        carts: Carts,
        customers: Customers,
        orders: Orders,
        schedule: Schedule,
        rules: PriceRules,
        currency: Currency,
        pickup: bool,
        delivery: bool,
    ) -> None:
        self.db = db
        self.clock = clock
        self.carts = carts
        self.customers = customers
        self.orders = orders
        self.schedule = schedule
        self.rules = rules
        self.currency = currency
        self.pickup = pickup
        self.delivery = delivery

    def draft(self, customer_id: int) -> Draft | None:
        row = self.db.one("SELECT * FROM drafts WHERE customer_id = ?", customer_id)
        if row is None:
            return None
        return Draft(
            nonce=row["nonce"],
            fulfilment=row["fulfilment"],
            address=row["address"],
            phone=row["phone"],
            timing=row["timing"],
            due_at=row["due_at"],
            note=row["note"],
        )

    def begin(self, customer_id: int) -> Quote:
        """Start, or pick up where the customer left off."""
        if self.draft(customer_id) is None:
            only = None
            if self.pickup != self.delivery:
                only = "pickup" if self.pickup else "delivery"
            self.db.execute(
                "INSERT INTO drafts (customer_id, nonce, fulfilment) VALUES (?, ?, ?)",
                customer_id,
                secrets.token_hex(6),
                only,
            )
        return self.quote(customer_id)

    def quote(self, customer_id: int) -> Quote:
        """Work the order out again from the menu, the hours and the clock as they are now."""
        draft = self.draft(customer_id)
        if draft is None:
            raise ShopError("That order isn't being put together any more. Open your cart.")
        cart = self.carts.get(customer_id)
        if not cart.lines:
            raise ShopError("Your cart is empty.")
        if cart.problems:
            line = cart.problems[0]
            raise ShopError(f"{line.name}: {line.problem}. Please change your cart first.")
        self._check_taking_orders()
        if self.orders.waiting(customer_id) >= MAX_WAITING_ORDERS:
            raise ShopError(
                f"You have {MAX_WAITING_ORDERS} orders waiting for an answer. "
                "Please wait for one of them first."
            )
        if draft.delivery and cart.subtotal < self.rules.delivery_minimum:
            minimum = self.currency.format(self.rules.delivery_minimum)
            # Not an error: the customer can add food or switch to pickup.
            draft = self._replace(customer_id, fulfilment=None)
            if not self.pickup:
                raise ShopError(f"Delivery starts at {minimum} of food.")
        if draft.timing and not self._timing_still_good(draft):
            draft = self._replace(customer_id, timing=None, due_at=None)
        return Quote(
            draft=draft,
            cart=cart,
            totals=price_order(cart.subtotal, delivery=draft.delivery, rules=self.rules),
            step=self._next_step(draft),
        )

    def _check_taking_orders(self) -> None:
        if self.schedule.paused:
            raise ShopError("The kitchen isn't taking orders right now. Please try again later.")
        if not self.schedule.asap_possible() and not self.schedule.slots():
            raise ShopError("There are no free times in the next days. Please try again later.")

    def _timing_still_good(self, draft: Draft) -> bool:
        if draft.timing == "asap":
            return self.schedule.asap_possible()
        return draft.due_at is not None and self.schedule.slot_still_good(draft.due_at)

    @staticmethod
    def _next_step(draft: Draft) -> Step:
        if draft.fulfilment is None:
            return Step.FULFILMENT
        if draft.delivery and draft.address is None:
            return Step.ADDRESS
        if draft.timing is None:
            return Step.TIME
        if draft.phone is None:
            return Step.PHONE
        return Step.REVIEW

    def _replace(self, customer_id: int, **changes: Any) -> Draft:
        for column, value in changes.items():
            self.db.execute(
                f"UPDATE drafts SET {column} = ? WHERE customer_id = ?",  # noqa: S608
                value,
                customer_id,
            )
        draft = self.draft(customer_id)
        if draft is None:
            raise ShopError("That order isn't being put together any more. Open your cart.")
        return draft

    # The answers

    def choose_fulfilment(self, customer_id: int, fulfilment: str) -> Quote:
        if not {"pickup": self.pickup, "delivery": self.delivery}.get(fulfilment):
            raise ShopError("That isn't offered at the moment.")
        short = self.rules.delivery_minimum - self.carts.get(customer_id).subtotal
        if fulfilment == "delivery" and short > 0:
            raise ShopError(
                f"Delivery starts at {self.currency.format(self.rules.delivery_minimum)} "
                f"of food. Add {self.currency.format(short)} more, or choose pickup."
            )
        self._replace(customer_id, fulfilment=fulfilment)
        return self.quote(customer_id)

    def set_address(self, customer_id: int, address: str) -> Quote:
        self._replace(customer_id, address=address)
        self.customers.save_address(customer_id, address)
        return self.quote(customer_id)

    def set_phone(self, customer_id: int, phone: str) -> Quote:
        self._replace(customer_id, phone=phone)
        self.customers.save_phone(customer_id, phone)
        return self.quote(customer_id)

    def choose_asap(self, customer_id: int) -> Quote:
        if not self.schedule.asap_possible():
            raise ShopError("It's too late for that now. Please pick a time.")
        self._replace(customer_id, timing="asap", due_at=None)
        return self.quote(customer_id)

    def choose_slot(self, customer_id: int, due_at: int) -> Quote:
        if not self.schedule.slot_still_good(due_at):
            raise ShopError("That time is no longer free. Please pick another.")
        self._replace(customer_id, timing="slot", due_at=due_at)
        return self.quote(customer_id)

    def set_note(self, customer_id: int, note: str | None) -> Quote:
        if note is not None:
            note = " ".join(note.split())
            if len(note) > MAX_NOTE:
                raise ShopError(f"Keep the note under {MAX_NOTE} characters, please.")
        self._replace(customer_id, note=note or None)
        return self.quote(customer_id)

    def change(self, customer_id: int, step: Step) -> Quote:
        """Ask one of the questions again."""
        cleared: dict[Step, dict[str, None]] = {
            Step.FULFILMENT: {"fulfilment": None},
            Step.ADDRESS: {"address": None},
            Step.TIME: {"timing": None, "due_at": None},
            Step.PHONE: {"phone": None},
        }
        self._replace(customer_id, **cleared.get(step, {}))
        return self.quote(customer_id)

    # The confirm button

    def confirm(self, customer_id: int, nonce: str, fingerprint: str) -> Placed:
        """Place the order the customer saw, exactly once.

        The nonce belongs to one checkout, so a second tap finds the order the first one made.
        The fingerprint stands for what was on the screen, so a price or menu change in the
        meantime shows the new total instead of quietly charging it.
        """
        existing = self.orders.by_nonce(customer_id, nonce)
        if existing is not None:
            return Placed(existing, is_new=False)
        quote = self.quote(customer_id)
        if (
            quote.step is not Step.REVIEW
            or quote.draft.nonce != nonce
            or quote.fingerprint != fingerprint
        ):
            raise QuoteChanged("Something in this order has changed. Please check it again.")
        draft, totals = quote.draft, quote.totals
        order_id = self.db.insert(
            "INSERT INTO orders (customer_id, nonce, status, fulfilment, name, phone, address, "
            "note, asap, due_at, subtotal, delivery_fee, tax, total, placed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            customer_id,
            nonce,
            Status.PLACED,
            draft.fulfilment,
            self.customers.get(customer_id).name,
            draft.phone,
            draft.address if draft.delivery else None,
            draft.note,
            int(draft.timing == "asap"),
            draft.due_at,
            totals.subtotal,
            totals.delivery_fee,
            totals.tax,
            totals.total,
            self.clock.timestamp(),
        )
        for line in quote.cart.lines:
            self.db.execute(
                "INSERT INTO order_items (order_id, item_id, name, options, option_names, "
                "unit_price, quantity, counted) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                order_id,
                line.item.id,
                line.item.name,
                line.chosen.code,
                line.chosen.names,
                line.price,
                line.quantity,
                int(line.item.stock is not None),
            )
            self.db.execute(
                "UPDATE items SET stock = stock - ? WHERE id = ?", line.quantity, line.item.id
            )
        self.orders.log(order_id, Status.PLACED, customer_id)
        self.db.execute("DELETE FROM drafts WHERE customer_id = ?", customer_id)
        self.carts.clear(customer_id)
        return Placed(self.orders.get(order_id), is_new=True)
