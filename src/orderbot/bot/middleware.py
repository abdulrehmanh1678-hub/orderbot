"""One transaction around every update, and one place that turns errors into words."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, TelegramObject, Update

from orderbot.bot.outbox import Markup, Outbox, Screen
from orderbot.errors import ShopError
from orderbot.shop.shop import Shop

log = logging.getLogger(__name__)
Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]

APOLOGY = "Something went wrong on our side and nothing was changed. Please try again."


class Reply:
    """How a handler answers the person whose message or button press it is handling."""

    def __init__(self, outbox: Outbox, event: Message | CallbackQuery) -> None:
        self.outbox = outbox
        self.event = event
        self.answered = False
        assert event.from_user is not None  # noqa: S101 - checked by UnitOfWork
        self.chat_id = event.from_user.id

    @property
    def tapped_message(self) -> int | None:
        """The message whose button was pressed, if a button was pressed."""
        if isinstance(self.event, CallbackQuery) and self.event.message is not None:
            return self.event.message.message_id
        return None

    def show(self, screen: Screen) -> None:
        """Replace the screen the button was on, or send a new one after a typed message."""
        text, markup = screen
        if self.tapped_message is not None:
            self.outbox.edit(self.chat_id, self.tapped_message, text, markup)
        else:
            self.outbox.send(self.chat_id, text, markup)

    def say(self, text: str, markup: Markup | None = None) -> None:
        """Send a separate message."""
        self.outbox.send(self.chat_id, text, markup)

    def toast(self, text: str = "", *, alert: bool = False) -> None:
        """A brief notice over the chat after a button press, or a message after a typed one."""
        if isinstance(self.event, CallbackQuery):
            if not self.answered:
                self.answered = True
                self.outbox.toast(self.chat_id, self.event.id, text, alert=alert)
        elif text:
            self.outbox.send(self.chat_id, _as_html(text))


def _as_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class UnitOfWork(BaseMiddleware):
    """Everything one update changes is saved together with its id, or not at all.

    Telegram repeats an update when the bot stops before confirming it. Because the id is part
    of the same transaction, a repeat is recognised if the first try was saved, and handled
    from scratch if it wasn't.
    """

    def __init__(self, shop: Shop, outbox: Outbox) -> None:
        self.shop = shop
        self.outbox = outbox

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> None:
        if not isinstance(event, Update):
            return
        inner = event.message or event.callback_query
        if inner is None or not _is_private(inner):
            return
        try:
            with self.shop.db.transaction():
                if not self._claim(event):
                    log.info("Update %s was already handled.", event.update_id)
                    return
                reply = Reply(self.outbox, inner)
                self._remember(inner)
                await handler(event, {**data, "reply": reply, "shop": self.shop})
                reply.toast()
        except ShopError as error:
            self._explain(event, inner, str(error))
        except Exception:
            log.exception("Update %s failed and was undone.", event.update_id)
            self._explain(event, inner, APOLOGY)

    def _claim(self, event: Update) -> bool:
        cursor = self.shop.db.execute(
            "INSERT OR IGNORE INTO handled_updates (update_id, at) VALUES (?, ?)",
            event.update_id,
            self.shop.clock.timestamp(),
        )
        return cursor.rowcount == 1

    def _remember(self, inner: Message | CallbackQuery) -> None:
        user = inner.from_user
        assert user is not None  # noqa: S101 - checked by _is_private
        self.shop.customers.seen(user.id, user.full_name, user.username)

    def _explain(self, event: Update, inner: Message | CallbackQuery, text: str) -> None:
        with self.shop.db.transaction():
            self._claim(event)
            Reply(self.outbox, inner).toast(text, alert=True)


def _is_private(inner: Message | CallbackQuery) -> bool:
    message = inner if isinstance(inner, Message) else inner.message
    return (
        inner.from_user is not None
        and message is not None
        and message.chat.type == ChatType.PRIVATE
    )


class StopTyping(BaseMiddleware):
    """Pressing any button ends the question the bot was waiting to have answered in text."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        state: FSMContext | None = data.get("state")
        if state is not None and data.get("raw_state") is not None:
            await state.clear()
            data["raw_state"] = None
        return await handler(event, data)
