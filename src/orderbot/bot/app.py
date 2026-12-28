"""Putting the bot together and keeping it running."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sqlite3
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import PRODUCTION, TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramConflictError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import GetUpdates
from aiogram.types import BotCommand, Update
from pydantic import ValidationError

from orderbot.bot.callbacks import OwnerOrder
from orderbot.bot.customer import customer_router
from orderbot.bot.customer_views import status_notice
from orderbot.bot.middleware import StopTyping, UnitOfWork
from orderbot.bot.outbox import Courier, Outbox
from orderbot.bot.owner import owner_router
from orderbot.bot.owner_views import order_card
from orderbot.bot.storage import DatabaseStorage
from orderbot.bot.views import button, keyboard
from orderbot.clock import Clock
from orderbot.config import Business, Settings
from orderbot.db import Database
from orderbot.errors import ConfigError
from orderbot.shop.shop import Shop

log = logging.getLogger(__name__)

COMMANDS = [
    ("menu", "See the menu"),
    ("cart", "Your cart"),
    ("orders", "Your orders"),
    ("info", "Hours and address"),
    ("cancel", "Stop what you were typing"),
]
CHORES_EVERY = 20.0
POLL_SECONDS = 30
SAVE_AGAIN_AFTER = 5.0
# Telegram keeps an unconfirmed update for a day, so an id is safe to forget after two.
REMEMBER_UPDATES = 2 * 24 * 60 * 60


class GetRawUpdates(GetUpdates):
    """Fetch updates as plain data, so that one odd update can't spoil the whole batch."""

    __returning__ = list[dict[str, Any]]


class App:
    def __init__(self, settings: Settings, business: Business, clock: Clock | None = None) -> None:
        self.settings = settings
        self.clock = clock or Clock()
        self.db = Database(settings.database)
        self.shop = Shop(business, self.db, self.clock)
        self.outbox = Outbox(self.db, self.clock)
        server = PRODUCTION
        if settings.api_url:
            server = TelegramAPIServer.from_base(settings.api_url)
        self.bot = Bot(
            settings.token,
            session=AiohttpSession(api=server),
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.courier = Courier(
            self.bot, self.outbox, lambda order: order_card(self.shop, self.shop.orders.get(order))
        )
        self.dispatcher = Dispatcher(storage=DatabaseStorage(self.db))
        self.dispatcher.update.outer_middleware(UnitOfWork(self.shop, self.outbox))
        self.dispatcher.callback_query.outer_middleware(StopTyping())
        # Owners first: an owner's command that a customer sends falls through to the
        # customer's router, which doesn't know it.
        self.dispatcher.include_routers(
            owner_router(settings.owner_ids, self.outbox),
            customer_router(settings.owner_ids, self.outbox),
        )

    async def run(self, *, handle_signals: bool = True) -> None:
        """Take updates one at a time, in order, until the process is asked to stop."""
        stop = asyncio.Event()
        if handle_signals:
            loop = asyncio.get_running_loop()
            for number in (signal.SIGINT, signal.SIGTERM):
                # Windows has no such handlers. There, Ctrl+C cancels this coroutine instead.
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(number, stop.set)
        polling = asyncio.create_task(self._poll(), name="polling")
        tasks = [
            polling,
            asyncio.create_task(self.courier.run(), name="courier"),
            asyncio.create_task(self._chores(), name="chores"),
            asyncio.create_task(stop.wait(), name="stop"),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if polling.done():
                polling.result()
            log.info("Stopping.")
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.bot.session.close()
            self.db.close()

    async def _poll(self) -> None:
        """Fetch updates and handle them one after another.

        Telegram counts a batch as received when the next one is asked for. That only happens
        once every update in it has been saved, so stopping at any point loses nothing.
        """
        await self._connect()
        fetch = GetRawUpdates(timeout=POLL_SECONDS, allowed_updates=["message", "callback_query"])
        delay = 1
        while True:
            try:
                updates: list[Any] = await self.bot(fetch, request_timeout=POLL_SECONDS + 15)
                for raw in updates:
                    await self._handle(raw)
                    fetch.offset = raw["update_id"] + 1
                if not updates:
                    # Everything so far is confirmed. After a week without updates Telegram goes on
                    # from a random number, and one below our offset would never reach us.
                    fetch.offset = None
            except (TelegramUnauthorizedError, TelegramNotFound) as error:
                raise ConfigError("Telegram doesn't accept this BOT_TOKEN any more.") from error
            except TelegramRetryAfter as error:
                await asyncio.sleep(error.retry_after)
            except TelegramConflictError:
                log.error("Another program is running with the same bot token. Stop one of them.")
                await asyncio.sleep(10)
            except (TelegramNetworkError, TelegramServerError, ClientDecodeError) as error:
                log.warning("Can't fetch updates (%s). Trying again.", type(error).__name__)
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)
            except sqlite3.Error:
                # A full disk, for example. The update stays with Telegram until this works.
                log.exception("Can't save to the database. Trying again.")
                await asyncio.sleep(SAVE_AGAIN_AFTER)
            else:
                delay = 1

    async def _handle(self, raw: dict[str, Any]) -> None:
        try:
            update = Update.model_validate(raw, context={"bot": self.bot})
        except ValidationError:
            # Something newer than the client library knows. Skipping it keeps the bot working.
            log.error("Update %s has an unknown form and was skipped.", raw.get("update_id"))
            return
        await self.dispatcher.feed_update(self.bot, update)

    async def _connect(self) -> None:
        delay = 1
        while True:
            try:
                me = await self.bot.me()
                # Polling doesn't work while a webhook from an earlier setup is still on.
                await self.bot.delete_webhook()
                await self.bot.set_my_commands(
                    [BotCommand(command=name, description=text) for name, text in COMMANDS]
                )
            except (TelegramUnauthorizedError, TelegramNotFound) as error:
                raise ConfigError("Telegram doesn't accept this BOT_TOKEN.") from error
            except TelegramRetryAfter as error:
                await asyncio.sleep(error.retry_after)
            except (TelegramNetworkError, TelegramServerError, ClientDecodeError) as error:
                reason = str(error).splitlines()[0]
                log.warning("Can't reach Telegram (%s). Trying again in %s s.", reason, delay)
                await asyncio.sleep(delay)
                delay = min(60, delay * 2)
            else:
                log.info("Connected as @%s.", me.username)
                return

    async def _chores(self) -> None:
        while True:
            try:
                self.do_chores()
            except Exception:
                log.exception("The chores failed. They run again shortly.")
            await asyncio.sleep(CHORES_EVERY)

    def do_chores(self) -> None:
        """See to orders nobody has answered, and forget old update ids."""
        orders, options = self.shop.orders, self.shop.options
        with self.db.transaction():
            for order in orders.give_up_on(options.give_up_after_minutes):
                self.outbox.send(order.customer_id, status_notice(self.shop, order))
                for owner in self.settings.owner_ids:
                    self.outbox.card(owner, order.id)
                    self.outbox.send(
                        owner,
                        f"Nobody answered order #{order.id} in time, so I turned it down "
                        "and told the customer.",
                    )
            # Nobody has to wake up for an order that is meant for tomorrow.
            awake = self.shop.schedule.within_hours()
            for order in orders.due_for_reminder(options.remind_after_minutes) if awake else []:
                for owner in self.settings.owner_ids:
                    self.outbox.send(
                        owner,
                        f"Order #{order.id} is still waiting for an answer.",
                        keyboard([button("Open it", OwnerOrder(id=order.id))]),
                    )
            self.db.execute(
                "DELETE FROM handled_updates WHERE at < ?",
                self.clock.timestamp() - REMEMBER_UPDATES,
            )
