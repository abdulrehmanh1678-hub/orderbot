"""Messages waiting to be sent, and the courier that delivers them.

A handler never talks to Telegram. It writes what should be sent into the ``outbox`` table, in the
same transaction as the change it reports. The courier sends the rows afterwards. If the bot stops
in between, the rows are still there when it starts again, so an accepted order can't go
unannounced. The price is that a stop between sending and ticking off can repeat one message.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from aiogram import Bot
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    SendMessage,
    SetMyCommands,
    TelegramMethod,
)
from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup, ReplyKeyboardRemove

from orderbot.clock import Clock
from orderbot.db import Database

log = logging.getLogger(__name__)

Markup = InlineKeyboardMarkup | ReplyKeyboardMarkup | ReplyKeyboardRemove
Screen = tuple[str, InlineKeyboardMarkup]

METHODS: dict[str, type[TelegramMethod[Any]]] = {
    "sendMessage": SendMessage,
    "editMessageText": EditMessageText,
    "answerCallbackQuery": AnswerCallbackQuery,
    "setMyCommands": SetMyCommands,
}
CARD = "card"
GIVE_UP_AFTER = 24 * 60 * 60
SLOWEST_RETRY = 60


class Outbox:
    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock
        self.wake = asyncio.Event()

    def _add(self, chat_id: int, method: str, payload: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO outbox (chat_id, method, payload, created_at) VALUES (?, ?, ?, ?)",
            chat_id,
            method,
            json.dumps(payload),
            self.clock.timestamp(),
        )
        self.wake.set()

    @staticmethod
    def _markup(markup: Markup | None) -> dict[str, Any]:
        if markup is None:
            return {}
        return {"reply_markup": markup.model_dump(mode="json", exclude_none=True)}

    def send(self, chat_id: int, text: str, markup: Markup | None = None) -> None:
        payload = {"chat_id": chat_id, "text": text, **self._markup(markup)}
        self._add(chat_id, "sendMessage", payload)

    def edit(self, chat_id: int, message_id: int, text: str, markup: Markup | None = None) -> None:
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            **self._markup(markup),
        }
        self._add(chat_id, "editMessageText", payload)

    def toast(self, chat_id: int, callback_id: str, text: str = "", *, alert: bool = False) -> None:
        """Answer a button press, which also stops the spinner on the button."""
        payload = {"callback_query_id": callback_id, "text": text[:200], "show_alert": alert}
        self._add(chat_id, "answerCallbackQuery", payload)

    def commands(self, chat_id: int, commands: list[tuple[str, str]]) -> None:
        payload = {
            "commands": [{"command": name, "description": text} for name, text in commands],
            "scope": {"type": "chat", "chat_id": chat_id},
        }
        self._add(chat_id, "setMyCommands", payload)

    def card(self, chat_id: int, order_id: int) -> None:
        """Show an order to an owner, or bring the message that shows it up to date.

        The text is written when it is sent, not now, so a late card still tells the truth.
        """
        self._add(chat_id, CARD, {"order_id": order_id})

    def is_empty(self) -> bool:
        return not self.db.value("SELECT count(*) FROM outbox")


def _was_accepted(answer: Any) -> bool:
    """Whether an answer the client library couldn't read still says the call worked."""
    if isinstance(answer, str | bytes):
        try:
            answer = json.loads(answer)
        except ValueError:
            return False
    return isinstance(answer, dict) and answer.get("ok") is True


class Courier:
    """Sends what is in the outbox, in order for each chat."""

    def __init__(self, bot: Bot, outbox: Outbox, render_card: Callable[[int], Screen]) -> None:
        self.bot = bot
        self.outbox = outbox
        self.db = outbox.db
        self.clock = outbox.clock
        self.render_card = render_card

    async def run(self) -> None:
        while True:
            self.outbox.wake.clear()
            try:
                wait = await self.deliver_due()
            except Exception:
                log.exception("Could not work through the outbox. Trying again shortly.")
                wait = 5.0
            try:
                await asyncio.wait_for(self.outbox.wake.wait(), timeout=wait)
            except TimeoutError:
                continue

    async def deliver_due(self) -> float | None:
        """Send everything that can go now. Returns the seconds until the next retry, if any."""
        while True:
            # Only the oldest message of each chat may go, so that nobody reads "ready"
            # before "accepted". A chat that has to wait doesn't hold up the others.
            rows = self.db.all(
                "SELECT * FROM outbox WHERE id IN (SELECT min(id) FROM outbox GROUP BY chat_id) "
                "ORDER BY id"
            )
            if not rows:
                return None
            now = self.clock.now().timestamp()
            due = [row for row in rows if row["due_at"] <= now]
            if not due:
                return float(max(0.05, min(row["due_at"] for row in rows) - now))
            for row in due:
                await self._deliver(row)

    async def _deliver(self, row: sqlite3.Row) -> None:
        try:
            await self._send(row)
        except TelegramRetryAfter as error:
            log.warning("Telegram asked to slow down for %s seconds.", error.retry_after)
            self._postpone(row, error.retry_after)
        except (TelegramNetworkError, TelegramServerError, ClientDecodeError) as error:
            if isinstance(error, ClientDecodeError) and _was_accepted(error.data):
                # Telegram took the message and only its answer was unfamiliar, perhaps because
                # the client library is older than the API. Sending again would repeat it.
                log.warning("Telegram's answer to message %s had an unknown form.", row["id"])
                self._done(row)
            elif row["method"] == "answerCallbackQuery":
                # Telegram forgets a button press within seconds. Not worth holding up the chat.
                self._done(row)
            elif self.clock.timestamp() - row["created_at"] > GIVE_UP_AFTER:
                log.error("Gave up on message %s to chat %s.", row["id"], row["chat_id"])
                self._done(row)
            else:
                log.warning("Could not reach Telegram (%s). Will retry.", type(error).__name__)
                self._postpone(row, min(SLOWEST_RETRY, 2 ** row["attempts"]))
        except (TelegramUnauthorizedError, TelegramNotFound):
            log.error("Telegram doesn't accept the bot token any more. Messages are being kept.")
            self._postpone(row, SLOWEST_RETRY)
        except TelegramForbiddenError:
            log.warning("Chat %s has blocked the bot or never started it.", row["chat_id"])
            self._done(row)
        except TelegramAPIError as error:
            # Sending it again would fail again, and would block the chat's later messages.
            log.error("Telegram refused message %s: %s", row["id"], error.message)
            self._done(row)
        else:
            self._done(row)

    async def _send(self, row: sqlite3.Row) -> None:
        payload = json.loads(row["payload"])
        if row["method"] == CARD:
            await self._send_card(row["chat_id"], payload["order_id"])
            return
        method = METHODS[row["method"]](**payload)
        if not isinstance(method, EditMessageText):
            try:
                await self.bot(method)
            except TelegramBadRequest as error:
                if "query is too old" not in error.message:
                    raise
            return
        if not await self._edit(method):
            payload.pop("message_id")
            await self.bot(SendMessage(**payload))

    async def _edit(self, method: EditMessageText) -> bool:
        """Edit a message. Returns False when it is gone and a new one is needed."""
        try:
            await self.bot(method)
        except TelegramBadRequest as error:
            if "message is not modified" in error.message:
                return True
            # Deleted, too old, or anything else. A new message says the same, and if the text
            # itself is at fault, Telegram refuses that one too.
            log.info("Could not edit a message (%s). Sending a new one.", error.message)
            return False
        return True

    async def _send_card(self, chat_id: int, order_id: int) -> None:
        text, markup = self.render_card(order_id)
        message_id = self.db.value(
            "SELECT message_id FROM cards WHERE order_id = ? AND chat_id = ?", order_id, chat_id
        )
        if message_id is not None:
            edit = EditMessageText(
                chat_id=chat_id, message_id=message_id, text=text, reply_markup=markup
            )
            if await self._edit(edit):
                return
        sent = await self.bot(SendMessage(chat_id=chat_id, text=text, reply_markup=markup))
        self.db.execute(
            "INSERT INTO cards (order_id, chat_id, message_id) VALUES (?, ?, ?) "
            "ON CONFLICT (order_id, chat_id) DO UPDATE SET message_id = excluded.message_id",
            order_id,
            chat_id,
            sent.message_id,
        )

    def _done(self, row: sqlite3.Row) -> None:
        self.db.execute("DELETE FROM outbox WHERE id = ?", row["id"])

    def _postpone(self, row: sqlite3.Row, seconds: float) -> None:
        self.db.execute(
            "UPDATE outbox SET attempts = attempts + 1, due_at = ? WHERE id = ?",
            self.clock.now().timestamp() + seconds,
            row["id"],
        )
