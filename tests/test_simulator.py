"""The stand-in has to be strict, or passing against it would mean little."""

from __future__ import annotations

import pytest

from orderbot.simulator.markup import Refused, plain_text
from orderbot.simulator.telegram import FakeTelegram, Person


@pytest.fixture
def telegram() -> FakeTelegram:
    telegram = FakeTelegram("1:x")
    telegram.add_person(Person(5, "Sam", started=True))
    return telegram


def keyboard(*data: str) -> dict:
    return {"inline_keyboard": [[{"text": "Go", "callback_data": one}] for one in data]}


def test_plain_text():
    assert plain_text('<b>Hi</b> <a href="tg://user?id=1">Sam &amp; co</a> &lt;3') == (
        "Hi Sam & co <3"
    )


@pytest.mark.parametrize("html", ["<b>open", "a < b", "<b><i>x</b></i>", "<h1>x</h1>", "</b>"])
def test_markup_telegram_would_refuse(html: str):
    with pytest.raises(Refused, match="can't parse entities"):
        plain_text(html)


@pytest.mark.parametrize(
    ("params", "error"),
    [
        ({"text": ""}, "message text is empty"),
        ({"text": "x" * 4097}, "message is too long"),
        ({"text": "x", "reply_markup": keyboard("d" * 65)}, "BUTTON_DATA_INVALID"),
        ({"text": "x", "reply_markup": keyboard("")}, "BUTTON_DATA_INVALID"),
        ({"text": "x", "reply_markup": keyboard(*["d"] * 101)}, "too long"),
        ({"text": "x", "chat_id": 6}, "chat not found"),
    ],
)
async def test_messages_telegram_would_refuse(telegram: FakeTelegram, params: dict, error: str):
    with pytest.raises(Refused, match=error):
        await telegram.call("sendMessage", {"chat_id": 5} | params)


async def test_strangers_and_blocked_chats(telegram: FakeTelegram):
    telegram.add_person(Person(6, "Noor"))
    with pytest.raises(Refused, match="can't initiate conversation"):
        await telegram.call("sendMessage", {"chat_id": 6, "text": "x"})
    telegram.people[5].blocked = True
    with pytest.raises(Refused, match="blocked by the user"):
        await telegram.call("sendMessage", {"chat_id": 5, "text": "x"})


async def test_edits(telegram: FakeTelegram):
    sent = await telegram.call("sendMessage", {"chat_id": 5, "text": "one"})
    edit = {"chat_id": 5, "message_id": sent["message_id"], "text": "two"}
    await telegram.call("editMessageText", edit)
    with pytest.raises(Refused, match="message is not modified"):
        await telegram.call("editMessageText", edit)
    with pytest.raises(Refused, match="message to edit not found"):
        await telegram.call("editMessageText", edit | {"message_id": 999})


async def test_a_press_can_be_answered_once(telegram: FakeTelegram):
    person = telegram.people[5]
    await telegram.call("sendMessage", {"chat_id": 5, "text": "x", "reply_markup": keyboard("d")})
    telegram.press(person, person.messages[-1], "d")
    update = (await telegram.call("getUpdates", {}))[-1]
    answer = {"callback_query_id": update["callback_query"]["id"], "text": "ok"}
    assert await telegram.call("answerCallbackQuery", answer)
    with pytest.raises(Refused, match="query is too old"):
        await telegram.call("answerCallbackQuery", answer)


async def test_updates_repeat_until_confirmed(telegram: FakeTelegram):
    first = telegram.write(telegram.people[5], "one")
    telegram.write(telegram.people[5], "two")
    assert len(await telegram.call("getUpdates", {})) == 2
    assert len(await telegram.call("getUpdates", {})) == 2
    assert len(await telegram.call("getUpdates", {"offset": first + 1})) == 1


async def test_unknown_calls(telegram: FakeTelegram):
    with pytest.raises(Refused, match="method not found"):
        await telegram.call("sendInvoice", {})
