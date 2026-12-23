"""A shop, its bot, a stand-in for Telegram and the people using it."""

from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiohttp import web

from orderbot.bot.app import App
from orderbot.clock import Clock
from orderbot.config import Business, Settings, load_business
from orderbot.db import Database
from orderbot.shop.shop import Shop
from orderbot.simulator.telegram import ChatMessage, FakeTelegram, Person

CONFIG = Path(__file__).parent.parent / "config" / "business.toml"
TOKEN = "123456:TEST-token"
CITY = ZoneInfo("America/Chicago")
# A Friday, when the sample shop is open from 11:00 to 22:00.
FRIDAY_NOON = datetime(2026, 6, 12, 12, 0, tzinfo=CITY)


class TestClock(Clock):
    """Starts when a test says and keeps ticking, and can be moved forward."""

    __test__ = False

    def __init__(self, start: datetime = FRIDAY_NOON) -> None:
        self.start = start
        self.began = time.monotonic()

    def now(self) -> datetime:
        return self.start + timedelta(seconds=time.monotonic() - self.began)

    def set(self, moment: datetime) -> None:
        self.start, self.began = moment, time.monotonic()

    def advance(self, **parts: float) -> None:
        self.start += timedelta(**parts)


def business(**orders: object) -> Business:
    """The sample business, with some of its order rules changed."""
    sample = load_business(CONFIG)
    raw = sample.model_dump()
    raw["orders"] |= orders
    return Business.model_validate(raw)


OPENED: list[Database] = []


def make_shop(rules: Business | None = None, clock: Clock | None = None) -> Shop:
    db = Database(":memory:")
    OPENED.append(db)
    return Shop(rules or business(), db, clock or TestClock())


class User:
    """A person with the chat open. Buttons are found by the words on them."""

    def __init__(self, world: World, person: Person) -> None:
        self.world = world
        self.person = person
        self.id = person.id

    @property
    def bot_messages(self) -> list[ChatMessage]:
        return [message for message in self.person.messages if message.from_bot]

    @property
    def screen(self) -> str:
        return self.bot_messages[-1].text

    @property
    def texts(self) -> list[str]:
        return [message.text for message in self.bot_messages]

    @property
    def labels(self) -> list[str]:
        return [button["text"] for button in self.bot_messages[-1].buttons]

    @property
    def toast(self) -> str:
        return self.person.toasts[-1]["text"] if self.person.toasts else ""

    def find(self, label: str) -> tuple[ChatMessage, str]:
        """The newest button with this text, or whose text starts with it."""
        for matches in (str.__eq__, str.startswith):
            for message in reversed(self.bot_messages):
                for button in message.buttons:
                    if matches(button["text"], label):
                        return message, button["callback_data"]
        raise AssertionError(f"No button {label!r}. The screen says:\n{self.screen}\n{self.labels}")

    async def say(self, *texts: str) -> None:
        for text in texts:
            self.world.telegram.write(self.person, text)
            await self.world.settle()

    async def tap(self, *labels: str) -> None:
        for label in labels:
            message, data = self.find(label)
            self.world.telegram.press(self.person, message, data)
            await self.world.settle()

    async def tap_quickly(self, label: str, times: int) -> None:
        """Press the same button several times before the bot has answered once."""
        message, data = self.find(label)
        for _ in range(times):
            self.world.telegram.press(self.person, message, data)
        await self.world.settle()

    async def press_data(self, data: str) -> None:
        """What a modified client could do: send button data the bot never offered."""
        self.world.telegram.press(self.person, self.bot_messages[-1], data)
        await self.world.settle()

    async def share_contact(self, of: int | None = None) -> None:
        self.world.telegram.share_contact(self.person, of=of)
        await self.world.settle()

    async def fill_cart(self) -> None:
        """Two lentil bowls and a garlic flatbread: $22.95."""
        await self.say("/menu")
        await self.tap("Bowls", "Smoky lentil bowl", "Add to cart", "+")
        await self.tap("Back", "Back to the menu", "Flatbreads", "Garlic flatbread", "Add to cart")

    async def order_pickup(self) -> int:
        """Order the cart above for pickup as soon as possible. Returns the order's number."""
        await self.fill_cart()
        await self.tap("Cart", "Check out", "Pickup", "As soon as possible")
        if "phone number" in self.screen or "share" in self.screen:
            await self.say("+1 555 0142")
        else:
            await self.tap("Use")
        await self.tap("Place order")
        return int(self.world.app.db.value("SELECT max(id) FROM orders"))


class World:
    def __init__(self, folder: Path, rules: Business, owners: int = 1) -> None:
        self.clock = TestClock()
        self.telegram = FakeTelegram(TOKEN)
        self.rules = rules
        self.owners = [
            User(self, self.telegram.add_person(Person(1001 + n, f"Owner {n + 1}")))
            for n in range(owners)
        ]
        self.sam = self.customer(2001, "Sam", "sam_rivers")
        self.noor = self.customer(2002, "Noor <b>&")
        self.settings = Settings(
            token=TOKEN,
            owner_ids=frozenset(owner.id for owner in self.owners),
            business_file=CONFIG,
            database=folder / "orders.db",
        )
        self.app: App
        self._running: asyncio.Task[None] | None = None

    @property
    def owner(self) -> User:
        return self.owners[0]

    def customer(self, person_id: int, name: str, username: str | None = None) -> User:
        return User(self, self.telegram.add_person(Person(person_id, name, username)))

    async def open(self) -> None:
        server = web.Application()
        server.add_routes(self.telegram.routes())
        self._runner = web.AppRunner(server, access_log=None, shutdown_timeout=0.01)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = self._runner.addresses[0][1]
        self.settings = Settings(
            **{**self.settings.__dict__, "api_url": f"http://127.0.0.1:{port}"}
        )

    async def close(self) -> None:
        await self.stop_bot()
        await self._runner.cleanup()

    async def start_bot(self) -> None:
        self.app = App(self.settings, self.rules, self.clock)
        self._running = asyncio.create_task(self.app.run(handle_signals=False))

    async def stop_bot(self) -> None:
        """Stop between two updates. Tests that kill the process run it as a real one."""
        if self._running is not None:
            self._running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._running
            self._running = None

    def quiet(self) -> bool:
        return not self.telegram.updates and self.app.outbox.is_empty()

    async def settle(self, seconds: float = 10) -> None:
        """Wait until every update is handled and every message delivered."""
        limit = time.monotonic() + seconds
        while not self.quiet():
            if self._running is not None and self._running.done():
                self._running.result()
            if time.monotonic() > limit:
                rows = [dict(row) for row in self.app.db.all("SELECT * FROM outbox")]
                raise AssertionError(f"Still busy: {self.telegram.updates}, {rows}")
            if self.app.db.value("SELECT min(due_at) FROM outbox"):
                # Everything left is waiting to be tried again, so let that time pass.
                self.clock.advance(seconds=2)
                self.app.outbox.wake.set()
            await asyncio.sleep(0.001)
