"""What the day brought in, on a screen and as a CSV file."""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import IO

from orderbot.db import Database
from orderbot.money import Currency
from orderbot.shop.choices import with_choices
from orderbot.shop.hours import Schedule
from orderbot.shop.orders import OPEN


@dataclass(frozen=True)
class DayReport:
    """Orders completed on one day, by the shop's own clock."""

    day: date
    completed: int
    pickup: int
    delivery: int
    subtotal: int
    delivery_fees: int
    tax: int
    turned_down: int
    still_open: int
    best_sellers: list[tuple[str, int]]

    @property
    def total(self) -> int:
        return self.subtotal + self.delivery_fees + self.tax


class Reports:
    def __init__(self, db: Database, schedule: Schedule, currency: Currency) -> None:
        self.db = db
        self.schedule = schedule
        self.currency = currency

    def _bounds(self, first: date, last: date) -> tuple[int, int]:
        zone = self.schedule.zone
        start = datetime.combine(first, time(), tzinfo=zone)
        end = datetime.combine(last + timedelta(days=1), time(), tzinfo=zone)
        return int(start.timestamp()), int(end.timestamp())

    def day(self, day: date) -> DayReport:
        start, end = self._bounds(day, day)
        row = self.db.one(
            "SELECT count(*) AS completed, "
            "coalesce(sum(fulfilment = 'pickup'), 0) AS pickup, "
            "coalesce(sum(subtotal), 0) AS subtotal, "
            "coalesce(sum(delivery_fee), 0) AS fees, coalesce(sum(tax), 0) AS tax "
            "FROM orders WHERE completed_at >= ? AND completed_at < ?",
            start,
            end,
        )
        assert row is not None  # noqa: S101 - an aggregate always returns a row
        turned_down = self.db.value(
            "SELECT count(*) FROM order_events WHERE status IN ('rejected', 'cancelled') "
            "AND at >= ? AND at < ?",
            start,
            end,
        )
        best = self.db.all(
            "SELECT i.name, sum(i.quantity) AS sold FROM order_items i "
            "JOIN orders o ON o.id = i.order_id "
            "WHERE o.completed_at >= ? AND o.completed_at < ? "
            "GROUP BY i.item_id ORDER BY sold DESC, i.name LIMIT 5",
            start,
            end,
        )
        marks = ", ".join("?" * len(OPEN))
        still_open = self.db.value(
            f"SELECT count(*) FROM orders WHERE status IN ({marks})",  # noqa: S608
            *OPEN,
        )
        return DayReport(
            day=day,
            completed=row["completed"],
            pickup=row["pickup"],
            delivery=row["completed"] - row["pickup"],
            subtotal=row["subtotal"],
            delivery_fees=row["fees"],
            tax=row["tax"],
            turned_down=turned_down,
            still_open=still_open,
            best_sellers=[(line["name"], line["sold"]) for line in best],
        )

    def write_csv(self, file: IO[str], first: date, last: date) -> int:
        """Write every order placed between two dates. Returns how many there were."""
        writer = csv.writer(file)
        writer.writerow(
            ["order", "placed", "status", "type", "customer", "phone", "address", "items",
             "note", "food", "delivery", "tax", "total"]
        )  # fmt: skip
        count = 0
        for row in self._rows(first, last):
            writer.writerow([_safe_cell(cell) for cell in row])
            count += 1
        return count

    def _rows(self, first: date, last: date) -> Iterator[list[str]]:
        start, end = self._bounds(first, last)
        money = self.currency.plain
        for row in self.db.all(
            "SELECT * FROM orders WHERE placed_at >= ? AND placed_at < ? ORDER BY id", start, end
        ):
            lines = self.db.all(
                "SELECT name, option_names, quantity FROM order_items WHERE order_id = ? "
                "ORDER BY id",
                row["id"],
            )
            placed = self.schedule.local(datetime.fromtimestamp(row["placed_at"], UTC))
            yield [
                str(row["id"]),
                f"{placed:%Y-%m-%d %H:%M}",
                row["status"],
                row["fulfilment"],
                row["name"],
                row["phone"],
                row["address"] or "",
                "; ".join(
                    f"{line['quantity']} x {with_choices(line['name'], line['option_names'])}"
                    for line in lines
                ),
                row["note"] or "",
                money(row["subtotal"]),
                money(row["delivery_fee"]),
                money(row["tax"]),
                money(row["total"]),
            ]


def _safe_cell(text: str) -> str:
    """Stop a spreadsheet from running customer text that starts like a formula."""
    return f"'{text}" if text[:1] in {"=", "+", "-", "@", "\t", "\r"} else text
