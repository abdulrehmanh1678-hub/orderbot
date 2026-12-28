"""The whole business in one object, which is what the bot's handlers work with."""

from __future__ import annotations

from orderbot.clock import Clock
from orderbot.config import Business
from orderbot.db import Database
from orderbot.shop.carts import Carts
from orderbot.shop.catalog import Catalog
from orderbot.shop.checkout import Checkout
from orderbot.shop.choices import EXTRAS, PICK_ANY, PICK_ONE, Choices, parse_options
from orderbot.shop.customers import Customers
from orderbot.shop.hours import Schedule
from orderbot.shop.orders import Orders
from orderbot.shop.reports import Reports


class Shop:
    def __init__(self, business: Business, db: Database, clock: Clock) -> None:
        self.info = business.business
        self.options = business.orders
        self.money = business.money
        self.rules = business.rules
        self.db = db
        self.clock = clock
        self.catalog = Catalog(db, self.money)
        self.choices = Choices(db)
        self.carts = Carts(db, self.catalog, self.choices)
        self.customers = Customers(db)
        self.schedule = Schedule(
            db,
            clock,
            timezone=business.business.timezone,
            prep_minutes=business.orders.prep_minutes,
            slot_minutes=business.orders.slot_minutes,
            days_ahead=business.orders.days_ahead,
        )
        self.orders = Orders(db, clock, self.carts)
        self.checkout = Checkout(
            db,
            clock,
            carts=self.carts,
            customers=self.customers,
            orders=self.orders,
            schedule=self.schedule,
            rules=self.rules,
            currency=self.money,
            pickup=business.orders.pickup,
            delivery=business.orders.delivery,
        )
        self.reports = Reports(db, self.schedule, self.money)
        self._seed(business)

    def _seed(self, business: Business) -> None:
        """Copy the starting menu and hours in, once. After that the owner edits them in chat."""
        with self.db.transaction():
            if self.db.value("SELECT value FROM flags WHERE name = 'seeded'"):
                return
            for section in business.menu:
                category = self.catalog.add_category(section.category)
                for item in section.items:
                    added = self.catalog.add_item(
                        category.id,
                        item.name,
                        self.money.from_decimal(item.price),
                        item.description,
                        item.stock,
                    )
                    for choice in item.choices:
                        options = parse_options("\n".join(choice.options), self.money)
                        self.choices.add(added.id, choice.name, PICK_ONE, options)
                    if item.extras:
                        options = parse_options("\n".join(item.extras), self.money)
                        self.choices.add(added.id, EXTRAS, PICK_ANY, options)
            for weekday, spans in business.weekly_hours.items():
                self.schedule.set_day(weekday, spans)
            self.db.execute("INSERT INTO flags (name, value) VALUES ('seeded', '1')")
