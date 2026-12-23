from __future__ import annotations

import asyncio
import re

import aiohttp
import pytest

from orderbot import cli
from orderbot.config import load_business, load_settings
from orderbot.db import Database
from orderbot.errors import ConfigError
from orderbot.shop.shop import Shop
from orderbot.simulator import demo
from orderbot.simulator.telegram import Fault
from tests.test_shop import place
from tests.world import CONFIG, TestClock, World, business

GOOD = {"BOT_TOKEN": "123:abc-DEF_1", "OWNER_IDS": "11, 22"}


def test_settings_from_the_environment():
    settings = load_settings(GOOD)
    assert settings.owner_ids == {11, 22}
    assert settings.api_url is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"BOT_TOKEN": ""}, "BOT_TOKEN is not set"),
        ({"BOT_TOKEN": "hello"}, "doesn't look like"),
        ({"OWNER_IDS": ""}, "nobody could accept orders"),
        ({"OWNER_IDS": "olive"}, "must be numbers"),
        ({"OWNER_IDS": "-100123"}, "ids of people"),
    ],
)
def test_wrong_settings_are_explained(change: dict[str, str], message: str):
    with pytest.raises(ConfigError, match=message):
        load_settings(GOOD | change)


def test_prices_in_the_file_are_exact():
    sample = load_business(CONFIG)
    assert sample.money.from_decimal(sample.menu[0].items[3].price) == 1690
    assert sample.rules.tax_basis_points == 825


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('"America/Chicago"', '"Mars/Base"', "unknown timezone"),
        ("price = 9.50", "price = 9.505", "too precise"),
        ("price = 9.50", "price = -1", "outside the range"),
        ("tax_percent = 8.25", "tax_percent = 8.255", "two decimal places"),
        ("pickup = true\ndelivery = true", "pickup = false\ndelivery = false", "turn on pickup"),
        ('mon = "closed"', 'monday = "closed"', "is not a day"),
        ('mon = "closed"', 'mon = "9 to late"', "couldn't read those hours"),
        ("days_ahead = 2", "days_ahed = 2", "days_ahed"),
        ("[business]", "[business", "not valid TOML"),
    ],
)
def test_mistakes_in_the_file_are_explained(tmp_path, old: str, new: str, message: str):
    text = CONFIG.read_text()
    assert old in text
    path = tmp_path / "business.toml"
    path.write_text(text.replace(old, new, 1))
    with pytest.raises(ConfigError, match=re.escape(message)):
        load_business(path)


def test_check_command(capsys):
    assert cli.main(["check", "--config", str(CONFIG)]) == 0
    assert "Copper Ladle Kitchen, 10 items" in capsys.readouterr().out
    assert cli.main(["check", "--config", "nowhere.toml"]) == 2
    assert "There is no settings file" in capsys.readouterr().err


def test_run_without_a_token(monkeypatch, capsys):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    assert cli.main(["run"]) == 2
    assert "@BotFather" in capsys.readouterr().err


def test_export_and_backup(tmp_path, monkeypatch, capsys):
    database = tmp_path / "orders.db"
    monkeypatch.setenv("ORDERBOT_DB", str(database))
    monkeypatch.setenv("ORDERBOT_CONFIG", str(CONFIG))
    assert cli.main(["export", str(tmp_path / "out.csv")]) == 2
    assert "no database" in capsys.readouterr().err

    shop = Shop(business(), Database(database), TestClock())
    place(shop, {1: 2})
    assert cli.main(["export", str(tmp_path / "out.csv")]) == 0
    assert "Smoky lentil bowl" in (tmp_path / "out.csv").read_text(encoding="utf-8-sig")
    assert cli.main(["backup", str(tmp_path / "copy.db")]) == 0
    assert Database(tmp_path / "copy.db").value("SELECT count(*) FROM orders") == 1
    assert cli.main(["backup", str(tmp_path / "copy.db")]) == 2
    shop.db.close()


async def test_a_wrong_token_stops_the_bot(make_world):
    world: World = await make_world(start=False)
    world.telegram.token = "999:other"
    await world.start_bot()
    with pytest.raises(ConfigError, match="doesn't accept this BOT_TOKEN"):
        await world._running
    world._running = None


async def test_the_bot_waits_for_telegram_at_the_start(make_world, caplog):
    world: World = await make_world(start=False)
    world.telegram.faults += [Fault("server_error", "getMe"), Fault("too_many", "getMe")]
    await world.start_bot()
    await world.sam.say("/start")
    assert "Can't reach Telegram" in caplog.text
    assert "Copper Ladle Kitchen" in world.sam.screen
    assert world.telegram.default_commands[0]["command"] == "menu"


async def test_the_demo_page(unused_tcp_port: int):
    running = asyncio.create_task(demo.run_demo(business(), unused_tcp_port))
    base = f"http://127.0.0.1:{unused_tcp_port}"

    async def person(session: aiohttp.ClientSession, number: int, wait_for: str) -> dict:
        for _ in range(500):
            async with session.get(f"{base}/state") as response:
                found = (await response.json())[number]
            if any(wait_for in message["text"] for message in found["messages"]):
                return found
            await asyncio.sleep(0.01)
        raise AssertionError(f"{wait_for!r} never came: {found}")

    async with aiohttp.ClientSession() as session:
        for _ in range(500):
            try:
                async with session.get(base) as response:
                    page = await response.text()
                break
            except aiohttp.ClientConnectorError:
                await asyncio.sleep(0.01)
        assert "nothing here goes through Telegram" in page
        sam = await person(session, 1, "Copper Ladle Kitchen")
        assert "We're open now." in sam["messages"][-1]["text"], "the demo never closes"
        message = sam["messages"][-1]
        data = message["markup"]["inline_keyboard"][0][0]["callback_data"]
        await session.post(
            f"{base}/act", json={"person": 2001, "message": message["id"], "data": data}
        )
        await person(session, 1, "What would you like?")
        await session.post(f"{base}/act", json={"person": 2001, "text": "/id"})
        await person(session, 1, "2001")
        await session.post(f"{base}/act", json={"person": 2001, "contact": True})
        await person(session, 1, "Thanks, I have your number.")
        owner = await person(session, 0, "Copper Ladle Kitchen")
        assert owner["owner"] is True
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
