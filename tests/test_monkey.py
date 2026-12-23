"""People pressing whatever is on their screen, in any order, for a long time."""

from __future__ import annotations

import logging
import random

import pytest

from orderbot.bot.middleware import APOLOGY
from orderbot.simulator.telegram import ChatMessage
from tests.world import User, World

WORDS = ["9.50", "3", "11-22", "Soup", "/cart", "/start", "/cancel", "🍲" * 300]
ANSWERS = {"Typing:address": "5 Sample Road", "Typing:phone": "+1 555 0142"}
# Purely random pressing wanders around the menu and never finishes an order, so people lean
# towards the buttons that lead somewhere.
FORWARD = (
    "Add to cart",
    "Cart:",
    "Check out",
    "Pickup",
    "Delivery",
    "As soon as",
    "Use ",
    "Place order",
    "Slow lamb",
    "Bowls",
    "Order this again",
    "Accept",
    "30 min",
    "Start preparing",
    "Mark as ready",
    "Out for",
    "Paid",
    "Turn down",
    "We're too",
    "Resume",
)


def check(world: World) -> None:
    """What has to be true whatever anybody presses."""
    db = world.app.db
    assert db.value("PRAGMA foreign_key_check") is None
    assert (db.value("SELECT min(stock) FROM items") or 0) >= 0
    wrong_totals = db.value(
        "SELECT count(*) FROM orders o WHERE subtotal != "
        "(SELECT sum(unit_price * quantity) FROM order_items WHERE order_id = o.id)"
    )
    assert wrong_totals == 0
    # One portion is always somewhere: on the shelf, or in an order that wasn't undone.
    shelf = db.value("SELECT stock FROM items WHERE id = 4")
    if shelf is not None:
        used = db.value(
            "SELECT coalesce(sum(i.quantity), 0) FROM order_items i "
            "JOIN orders o ON o.id = i.order_id "
            "WHERE i.item_id = 4 AND o.status NOT IN ('rejected', 'cancelled')"
        )
        assert shelf + used == 8


def orders(world: World) -> int:
    return int(world.app.db.value("SELECT count(*) FROM orders"))


def pick(chance: random.Random, person: User) -> tuple[ChatMessage, str] | None:
    """A button from the person's last few messages. Leaves alone what the checks rely on."""
    every = [
        (message, button)
        for message in person.bot_messages[-4:]
        for button in message.buttons
        if not button["callback_data"].startswith("eitm:4:")
    ]
    forward = [pair for pair in every if pair[1]["text"].startswith(FORWARD)]
    choices = forward if forward and chance.random() < 0.7 else every
    if not choices:
        return None
    message, button = chance.choice(choices)
    return message, button["callback_data"]


@pytest.mark.parametrize("seed", range(8))
async def test_random_pressing(make_world, caplog, seed: int):
    world: World = await make_world(owners=2, days_ahead=1)
    chance = random.Random(seed)
    people: list[User] = [*world.owners, world.sam, world.noor]
    for person in people:
        await person.say("/start")
    with caplog.at_level(logging.ERROR):
        for step in range(2500):
            # Long enough to be interesting, and on until enough orders were placed.
            if step >= 350 and orders(world) >= 5:
                break
            person = chance.choice(people)
            state = world.app.db.value(
                "SELECT state FROM conversations WHERE key = ?", f"{person.id}:{person.id}"
            )
            choice = pick(chance, person)
            if state in ANSWERS and chance.random() < 0.6:
                world.telegram.write(person.person, ANSWERS[state])
            elif choice is None or chance.random() < 0.08:
                world.telegram.write(person.person, chance.choice(WORDS))
            else:
                for _ in range(chance.choice([1, 1, 1, 2])):
                    world.telegram.press(person.person, *choice)
            if chance.random() < 0.6:
                await world.settle()
            if chance.random() < 0.02:
                await world.stop_bot()
                await world.start_bot()
        await world.settle()
        check(world)
    assert orders(world) >= 5, "the test only means something if orders were placed"
    toasts = [toast["text"] for person in people for toast in person.person.toasts]
    assert APOLOGY not in toasts
    assert not any(APOLOGY in text for person in people for text in person.texts)
    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert [record.getMessage() for record in errors] == []
