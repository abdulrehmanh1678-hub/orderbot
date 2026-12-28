"""Bad connections, slow-downs, blocked chats and restarts at the worst moment."""

from __future__ import annotations

import asyncio
import os
import signal
import sqlite3
import subprocess
import sys

import pytest

from orderbot.db import Database
from orderbot.shop.orders import Status
from orderbot.simulator.markup import Refused
from orderbot.simulator.telegram import Fault
from tests.world import CONFIG, TOKEN, World


@pytest.mark.parametrize("kind", ["lost_request", "server_error", "too_many"])
async def test_a_failed_send_is_tried_again(world: World, kind: str):
    await world.sam.order_pickup()
    world.telegram.faults.append(Fault(kind, "sendMessage", times=2))
    await world.owner.tap("Accept", "15 min")
    assert sum("is accepted" in text for text in world.sam.texts) == 1


async def test_messages_keep_their_order_when_one_is_delayed(world: World):
    await world.sam.say("/start")
    await world.noor.say("/start")
    world.telegram.faults.append(Fault("server_error", "sendMessage"))
    with world.app.db.transaction():
        for number in range(1, 4):
            world.app.outbox.send(world.sam.id, f"Sam {number}")
        world.app.outbox.send(world.noor.id, "Noor 1")
    while "Noor 1" not in world.noor.texts:
        await asyncio.sleep(0.001)
    assert "Sam 2" not in world.sam.texts, "Sam's later messages wait for the first"
    await world.settle()
    assert world.sam.texts[-3:] == ["Sam 1", "Sam 2", "Sam 3"]


async def test_a_lost_answer_can_repeat_a_message_but_never_an_order(world: World):
    """Telegram has no way to say "send this once", so this is the best a bot can do."""
    world.telegram.faults.append(Fault("lost_answer", "sendMessage"))
    await world.sam.order_pickup()
    assert world.app.db.value("SELECT count(*) FROM orders") == 1


async def test_a_lost_answer_to_a_card_still_leaves_one_that_works(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "As soon as possible")
    await sam.say("+1 555 0142")
    world.telegram.faults.append(Fault("lost_answer", "sendMessage"))
    await sam.tap("Place order")
    await world.owner.tap("Accept", "15 min")
    assert "Order #1: accepted" in world.owner.screen


async def test_an_answer_in_an_unknown_form_is_not_sent_again(world: World):
    world.telegram.faults.append(Fault("strange_answer", "sendMessage"))
    await world.sam.say("/start")
    assert len(world.sam.bot_messages) == 1


async def test_an_update_in_an_unknown_form_is_skipped(world: World, caplog):
    world.telegram.push({"message": {"something": "from the future"}})
    await world.sam.say("/start")
    assert "has an unknown form and was skipped" in caplog.text
    assert "Copper Ladle Kitchen" in world.sam.screen


async def test_failed_polling_is_tried_again(world: World):
    world.telegram.faults += [Fault("server_error", "getUpdates"), Fault("too_many", "getUpdates")]
    await world.sam.say("/start")
    assert "Copper Ladle Kitchen" in world.sam.screen


async def test_the_bot_still_hears_after_a_quiet_week(make_world, monkeypatch):
    monkeypatch.setattr("orderbot.bot.app.POLL_SECONDS", 0)
    world: World = await make_world()
    await world.sam.say("/start")
    while world.telegram.calls[-3:] != ["getUpdates"] * 3:
        await asyncio.sleep(0.01)
    world.telegram.pass_quiet_week()
    world.telegram.write(world.sam.person, "/info")
    for _ in range(200):
        await asyncio.sleep(0.01)
        if "12 Example Street" in world.sam.screen:
            break
    assert "12 Example Street" in world.sam.screen


async def test_an_update_that_cannot_be_saved_is_kept(world: World, monkeypatch):
    """With a full disk nothing can be saved, not even the apology."""
    real, failures = world.app.db.transaction, iter([1, 1])

    def transaction():
        if next(failures, None):
            raise sqlite3.OperationalError("database or disk is full")
        return real()

    monkeypatch.setattr(world.app.db, "transaction", transaction)
    monkeypatch.setattr("orderbot.bot.app.SAVE_AGAIN_AFTER", 0.01)
    await world.sam.say("/start")
    assert "Copper Ladle Kitchen" in world.sam.screen


async def test_a_blocked_chat_does_not_hold_up_the_others(world: World):
    await world.sam.order_pickup()
    world.sam.person.blocked = True
    await world.owner.tap("Accept", "15 min")
    assert "Order #1: accepted" in world.owner.screen
    await world.noor.say("/start")
    assert "Copper Ladle Kitchen" in world.noor.screen


async def test_a_deleted_message_is_replaced(world: World):
    await world.sam.order_pickup()
    owner = world.owner
    card, _ = owner.find("Accept")
    owner.person.messages.remove(card)
    await world.sam.tap("See the order", "Cancel this order", "Yes, cancel it")
    assert any("Order #1: cancelled" in text for text in owner.texts)


@pytest.mark.parametrize("why", ["MESSAGE_ID_INVALID", "message can't be edited"])
async def test_an_edit_telegram_refuses_becomes_a_new_message(world: World, monkeypatch, why: str):
    await world.sam.say("/menu")

    def refuse(params: object) -> None:
        raise Refused(400, f"Bad Request: {why}")

    monkeypatch.setattr(world.telegram, "_edit_message", refuse)
    await world.sam.tap("Bowls")
    assert "Smoky lentil bowl  $9.50" in world.sam.labels
    assert len(world.sam.bot_messages) == 2


async def test_a_message_telegram_refuses_is_dropped(world: World):
    world.app.outbox.send(world.sam.id, "<b>never closed")
    world.app.outbox.send(world.sam.id, "after it")
    world.telegram.people[world.sam.id].started = True
    await world.settle()
    assert world.sam.texts == ["after it"]


async def test_a_bug_in_a_handler_undoes_everything(world: World, monkeypatch, caplog):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "As soon as possible")
    await sam.say("+1 555 0142")

    def broken(customer_id: int) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(world.app.shop.carts, "clear", broken)
    await sam.tap("Place order")
    assert "Something went wrong on our side and nothing was changed" in sam.toast
    assert world.app.db.value("SELECT count(*) FROM orders") == 0
    monkeypatch.undo()
    await sam.tap("Place order")
    assert world.app.db.value("SELECT count(*) FROM orders") == 1


async def test_a_restart_between_any_two_steps_of_an_order(world: World):
    async def restart() -> None:
        await world.stop_bot()
        await world.start_bot()

    sam, owner = world.sam, world.owner
    await sam.say("/menu")
    for label in ("Bowls", "Slow lamb shank", "Add to cart", "Cart", "Check out", "Delivery"):
        await restart()
        await sam.tap(label)
    await restart()
    await sam.say("5 Sample Road")
    await restart()
    await sam.tap("Today")
    await restart()
    await sam.tap("18:00")
    await restart()
    await sam.say("+1 555 0142")
    await restart()
    await sam.tap("Place order")
    for label in (
        "Accept",
        "Start preparing",
        "Mark as ready",
        "Out for delivery",
        "Paid and handed over",
    ):
        await restart()
        await owner.tap(label)
    assert world.app.shop.orders.get(1).status is Status.COMPLETED
    assert world.app.shop.catalog.item(4).stock == 7


async def test_an_order_placed_while_telegram_is_unreachable_still_arrives(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "As soon as possible")
    await sam.say("+1 555 0142")
    world.telegram.faults += [
        Fault("lost_request", method, times=50) for method in ("sendMessage", "editMessageText")
    ]
    message, data = sam.find("Place order")
    world.telegram.press(sam.person, message, data)
    while world.telegram.updates:
        await asyncio.sleep(0.001)
    await world.stop_bot()
    assert not any("Order #1" in text for text in world.owner.texts)
    world.telegram.faults.clear()
    await world.start_bot()
    await world.settle()
    assert "Order #1: waiting for an answer" in world.owner.screen
    assert "Thank you! Order #1" in sam.screen


def start_process(world: World) -> subprocess.Popen[bytes]:
    env = os.environ | {
        "BOT_TOKEN": TOKEN,
        "OWNER_IDS": str(world.owner.id),
        "ORDERBOT_CONFIG": str(CONFIG),
        "ORDERBOT_DB": str(world.settings.database),
        "TELEGRAM_API_URL": str(world.settings.api_url),
    }
    return subprocess.Popen([sys.executable, "-m", "orderbot", "run"], env=env)


@pytest.mark.parametrize("moment", ["getUpdates", "sendMessage", "editMessageText"])
async def test_killing_the_process_while_an_order_is_placed(make_world, moment: str):
    """``kill -9`` at the moment the process makes its next call, then a fresh start."""
    world: World = await make_world()
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup")
    # Late in the evening by the real clock the shop may be closed, so keep it always open.
    with world.app.db.transaction():
        for day in range(7):
            world.app.db.execute("DELETE FROM hours WHERE weekday = ?", day)
            world.app.db.execute("INSERT INTO hours VALUES (?, 0, 1440)", day)
    await sam.tap("As soon as possible")
    await sam.say("+1 555 0142")
    message, data = sam.find("Place order")
    await world.stop_bot()

    process = start_process(world)
    try:
        while "getUpdates" not in world.telegram.calls[-1:]:
            await asyncio.sleep(0.01)

        def kill(method: str, params: object) -> None:
            if method == moment:
                process.send_signal(signal.SIGKILL)
                world.telegram.on_call = lambda method, params: None

        world.telegram.on_call = kill
        world.telegram.press(sam.person, message, data)
        await asyncio.to_thread(process.wait, 20)
        assert process.returncode == -signal.SIGKILL
        process = start_process(world)
        db = Database(world.settings.database)
        for _ in range(2000):
            if not world.telegram.updates and not db.value("SELECT count(*) FROM outbox"):
                break
            await asyncio.sleep(0.01)
        assert db.value("SELECT count(*) FROM orders") == 1
        assert db.value("SELECT count(*) FROM cart_lines") == 0
        db.close()
        assert any("Order #1: waiting for an answer" in text for text in world.owner.texts)
        assert any("Thank you! Order #1" in text for text in sam.texts)
    finally:
        process.kill()
        await asyncio.to_thread(process.wait, 20)
