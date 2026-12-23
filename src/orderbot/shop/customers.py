"""The people who order, and the details they let the bot remember."""

from __future__ import annotations

import re
from dataclasses import dataclass

from orderbot.db import Database
from orderbot.errors import ShopError

MAX_ADDRESS = 200


@dataclass(frozen=True)
class Customer:
    id: int
    name: str
    username: str | None
    phone: str | None
    address: str | None


def clean_phone(text: str) -> str:
    """Keep the way people group their digits, and refuse what can't be a phone number."""
    text = " ".join(text.split())
    digits = re.sub(r"\D", "", text)
    if not re.fullmatch(r"\+?[\d\s().-]+", text) or not 7 <= len(digits) <= 15:
        raise ShopError("That doesn't look like a phone number. Send it like +1 555 0100.")
    return text


def clean_address(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.splitlines()]
    address = ", ".join(line.rstrip(",") for line in lines if line)
    if len(address) < 5:
        raise ShopError("That's too short for an address. Send the street and the number.")
    if len(address) > MAX_ADDRESS:
        raise ShopError(f"Keep the address under {MAX_ADDRESS} characters, please.")
    return address


class Customers:
    def __init__(self, db: Database) -> None:
        self.db = db

    def seen(self, customer_id: int, name: str, username: str | None) -> None:
        """Remember who this is, with the name they use now."""
        self.db.execute(
            "INSERT INTO customers (id, name, username) VALUES (?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET name = excluded.name, username = excluded.username "
            "WHERE name != excluded.name OR username IS NOT excluded.username",
            customer_id,
            " ".join(name.split())[:64] or "Customer",
            username,
        )

    def get(self, customer_id: int) -> Customer:
        row = self.db.one("SELECT * FROM customers WHERE id = ?", customer_id)
        if row is None:
            raise ShopError("Send /start first, please.")
        return Customer(row["id"], row["name"], row["username"], row["phone"], row["address"])

    def save_phone(self, customer_id: int, phone: str) -> None:
        self.db.execute("UPDATE customers SET phone = ? WHERE id = ?", phone, customer_id)

    def save_address(self, customer_id: int, address: str) -> None:
        self.db.execute("UPDATE customers SET address = ? WHERE id = ?", address, customer_id)

    def forget_details(self, customer_id: int) -> None:
        """Drop the saved phone and address. Past orders keep theirs, as the shop's records."""
        self.db.execute(
            "UPDATE customers SET phone = NULL, address = NULL WHERE id = ?", customer_id
        )
        self.db.execute("DELETE FROM drafts WHERE customer_id = ?", customer_id)
