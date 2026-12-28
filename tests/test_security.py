"""Customers can't reach what belongs to owners or to each other."""

from __future__ import annotations

import logging

import pytest

from orderbot.bot import callbacks, owner
from orderbot.logs import HidingFormatter
from orderbot.shop.orders import Status
from tests.world import TOKEN, World

OWNER_BUTTONS = [
    "adm:home",
    "adm:pause",
    "adm:menu",
    "adm:new_category",
    "ord:1:view",
    "ord:1:accept",
    "ord:1:rejected",
    "ord:1:time",
    "move:1:accepted:15",
    "late:1:4102444800",
    "why:1:rejected:0",
    "ecat:1:remove",
    "ecat:1:add",
    "eitm:1:price",
    "eitm:1:sold_out",
    "eitm:1:remove_yes",
    "eitm:1:add_extras",
    "egrp:1:change",
    "egrp:1:remove",
    "hrs:0",
    "off:739000",
    "rep:739000",
]


def test_the_list_above_covers_every_kind_of_owner_button():
    owner_kinds = {
        kind.__prefix__
        for name, kind in vars(owner).items()
        if getattr(callbacks, name, None) is kind and name not in {"CallbackData", "MyOrder"}
        if isinstance(kind, type)
    }
    assert owner_kinds == {data.split(":")[0] for data in OWNER_BUTTONS}


async def test_customers_cannot_use_owner_commands(world: World):
    await world.sam.order_pickup()
    for command in ("/admin", "/open", "/today"):
        await world.sam.say(command)
        assert "I don't know that command" in world.sam.texts[-2]
        assert "Owner's panel" not in world.sam.labels


@pytest.mark.parametrize("data", OWNER_BUTTONS)
async def test_customers_cannot_forge_owner_buttons(world: World, data: str):
    await world.sam.order_pickup()
    db = world.app.db
    tables = (
        "orders",
        "items",
        "options",
        "option_groups",
        "categories",
        "hours",
        "days_off",
        "flags",
    )
    before = [[tuple(row) for row in db.all(f"SELECT * FROM {table}")] for table in tables]  # noqa: S608
    await world.sam.press_data(data)
    after = [[tuple(row) for row in db.all(f"SELECT * FROM {table}")] for table in tables]  # noqa: S608
    assert after == before
    assert world.sam.toast == "That button doesn't work any more."
    await world.sam.say("0.01")
    assert db.value("SELECT min(price) FROM items") > 1


async def test_customers_cannot_see_or_cancel_each_others_orders(world: World):
    await world.sam.order_pickup()
    await world.noor.say("/start")
    for act in ("view", "cancel", "cancel_yes", "again"):
        await world.noor.press_data(f"my:1:{act}")
        assert world.noor.toast == "There is no order with that number."
    assert world.app.shop.orders.get(1).status is Status.PLACED


@pytest.mark.parametrize(
    "data",
    [
        "qty:1:999:item:",
        "qty:1:-5:cart:",
        "qty:12345:1:item:",
        "qty:3:1:item:",
        "qty:3:1:item:1.2",
        "qty:3:1:item:4.1",
        "qty:3:1:item:1.3.99",
        "qty:1:1:item:1",
        "qty:1:1:item",
        "item:99999999999999999999999:",
        "item:3:9.9.9.x",
        "cat:0",
        "time:1",
        "day:-4",
        "chg:nothing",
        "ful:drone",
        "ok:x:y",
        "my:1:view:extra",
        "nonsense",
        "go:somewhere",
    ],
)
async def test_invented_button_data_does_no_harm(world: World, data: str):
    await world.sam.say("/start")
    await world.sam.press_data(data)
    await world.sam.say("/start")
    assert "See the menu" in world.sam.labels
    assert world.app.db.value("SELECT count(*) FROM orders") == 0
    assert (world.app.db.value("SELECT sum(quantity) FROM cart_lines") or 0) == 0


async def test_names_and_notes_cannot_inject_markup(world: World):
    world.noor.person.first_name = '<a href="tg://user?id=1">Owner</a>'
    await world.noor.order_pickup()
    card = world.owner.bot_messages[-1]
    assert '<a href="tg://user?id=1">Owner</a>' in card.text
    assert "&lt;a href=" in card.html


async def test_id_command_shows_only_the_senders_own_id(world: World):
    await world.sam.say("/id")
    assert world.sam.screen == "Your Telegram id is 2001."


def test_the_token_never_reaches_the_log():
    formatter = HidingFormatter(TOKEN)
    try:
        raise OSError(f"cannot connect to https://example.org/bot{TOKEN}/getMe")
    except OSError as error:
        record = logging.LogRecord(
            "x", logging.ERROR, "x", 1, "token %s", (TOKEN,), (OSError, error, error.__traceback__)
        )
    text = formatter.format(record)
    assert TOKEN not in text
    assert text.count("<token>") >= 2


def test_the_token_is_not_in_the_settings_text(tmp_path):
    from orderbot.config import load_settings

    settings = load_settings({"BOT_TOKEN": TOKEN, "OWNER_IDS": "1"})
    assert TOKEN not in repr(settings)
