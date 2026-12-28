"""A small Telegram: it speaks the Bot API over HTTP on one side and has people on the other.

It covers the calls the bot makes and enforces the rules that matter to them: updates are
repeated until they are confirmed, a bot can't write to someone who never wrote to it, an edit
that changes nothing is an error, and markup and button limits are checked. It is written from
Telegram's public documentation. It is not Telegram, and passing against it is not proof of
passing against the real service.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from orderbot.simulator.markup import Refused, check_inline_keyboard, check_text, plain_text

BOT_ID = 7000000001
MAX_TOAST = 200
# getMe also says what the bot may do, and the client library insists on every field.
ABILITIES = [
    "can_join_groups",
    "can_read_all_group_messages",
    "supports_guest_queries",
    "supports_inline_queries",
    "needs_inline_query_location",
    "can_connect_to_business",
    "has_main_web_app",
    "has_topics_enabled",
    "allows_users_to_create_topics",
    "has_topic_sidebar",
    "can_manage_bots",
    "supports_join_request_queries",
]


@dataclass
class ChatMessage:
    id: int
    from_bot: bool
    html: str
    date: int
    markup: dict[str, Any] | None = None
    edits: int = 0

    @property
    def text(self) -> str:
        return plain_text(self.html) if self.from_bot else self.html

    @property
    def buttons(self) -> list[dict[str, str]]:
        rows = (self.markup or {}).get("inline_keyboard", [])
        return [button for row in rows for button in row]


@dataclass
class Person:
    id: int
    first_name: str
    username: str | None = None
    phone: str = "15550123"
    started: bool = False
    blocked: bool = False
    messages: list[ChatMessage] = field(default_factory=list)
    toasts: list[dict[str, Any]] = field(default_factory=list)
    commands: list[dict[str, str]] = field(default_factory=list)

    def user_json(self) -> dict[str, Any]:
        user = {"id": self.id, "is_bot": False, "first_name": self.first_name}
        return user | ({"username": self.username} if self.username else {})

    def chat_json(self) -> dict[str, Any]:
        return {"id": self.id, "type": "private", "first_name": self.first_name}


@dataclass
class Fault:
    """What should go wrong with a coming call.

    ``lost_answer`` does the work and then drops the connection, which is the nasty case: the
    bot can't tell it from a call that never arrived.
    """

    kind: str
    method: str | None = None
    times: int = 1


class FakeTelegram:
    def __init__(self, token: str) -> None:
        self.token = token
        self.people: dict[int, Person] = {}
        self.faults: list[Fault] = []
        self.calls: list[str] = []
        self.updates: deque[dict[str, Any]] = deque()
        self.default_commands: list[dict[str, str]] = []
        self.on_call: Callable[[str, dict[str, Any]], None] = lambda method, params: None
        self._open_queries: dict[str, int] = {}
        self._next = {"update": 500_000_001, "message": 1, "query": 1}
        self._arrived = asyncio.Event()

    def _number(self, kind: str) -> int:
        self._next[kind] += 1
        return self._next[kind] - 1

    # What people do

    def add_person(self, person: Person) -> Person:
        self.people[person.id] = person
        return person

    def pass_quiet_week(self) -> None:
        """After a week without updates, Telegram goes on counting from a random number."""
        self._next["update"] -= 1_000_000

    def push(self, update: dict[str, Any]) -> int:
        update_id = self._number("update")
        self.updates.append({"update_id": update_id, **update})
        self._arrived.set()
        return update_id

    def write(self, person: Person, text: str, **extra: Any) -> int:
        person.started, person.blocked = True, False
        message = ChatMessage(self._number("message"), False, text, int(time.time()))
        person.messages.append(message)
        content = extra or {"text": text}
        if text.startswith("/"):
            length = len(text.split()[0])
            content["entities"] = [{"type": "bot_command", "offset": 0, "length": length}]
        return self.push({"message": self._message_json(person, message) | content})

    def share_contact(self, person: Person, *, of: int | None = None) -> int:
        contact = {
            "phone_number": person.phone,
            "first_name": person.first_name,
            "user_id": person.id if of is None else of,
        }
        return self.write(person, f"Contact: {person.phone}", contact=contact)

    def press(self, person: Person, message: ChatMessage, data: str) -> int:
        """Press a button. ``data`` isn't checked, since a modified client can send anything."""
        query_id = str(self._number("query"))
        self._open_queries[query_id] = person.id
        return self.push(
            {
                "callback_query": {
                    "id": query_id,
                    "from": person.user_json(),
                    "chat_instance": str(person.id),
                    "data": data,
                    "message": self._message_json(person, message),
                }
            }
        )

    # What the bot calls

    def _message_json(self, person: Person, message: ChatMessage) -> dict[str, Any]:
        sender = self._me() if message.from_bot else person.user_json()
        data = {
            "message_id": message.id,
            "date": message.date,
            "chat": person.chat_json(),
            "from": sender,
        }
        if message.from_bot:
            data["text"] = message.text
            if message.buttons:
                data["reply_markup"] = message.markup
        return data

    @staticmethod
    def _me() -> dict[str, Any]:
        return {
            "id": BOT_ID,
            "is_bot": True,
            "first_name": "Order bot",
            "username": "simulated_order_bot",
        }

    async def call(self, method: str, params: dict[str, Any]) -> Any:
        self.calls.append(method)
        self.on_call(method, params)
        if method == "getUpdates":
            return await self._get_updates(params)
        handler = {
            "getMe": lambda _: self._me() | dict.fromkeys(ABILITIES, False),
            "deleteWebhook": lambda _: True,
            "setMyCommands": self._set_commands,
            "sendMessage": self._send_message,
            "editMessageText": self._edit_message,
            "answerCallbackQuery": self._answer_query,
        }.get(method)
        if handler is None:
            raise Refused(404, "Not Found: method not found")
        return handler(params)

    def _forget_before(self, offset: int) -> None:
        while self.updates and self.updates[0]["update_id"] < offset:
            self.updates.popleft()

    async def _get_updates(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        offset = int(params.get("offset", 0))
        self._forget_before(offset)
        deadline = time.monotonic() + min(float(params.get("timeout", 0)), 50)
        while not self.updates:
            self._arrived.clear()
            left = deadline - time.monotonic()
            try:
                await asyncio.wait_for(self._arrived.wait(), timeout=max(0, left))
            except TimeoutError:
                return []
            self._forget_before(offset)
        return list(self.updates)[:100]

    def _reachable(self, chat_id: Any) -> Person:
        person = self.people.get(int(chat_id))
        if person is None:
            raise Refused(400, "Bad Request: chat not found")
        if person.blocked:
            raise Refused(403, "Forbidden: bot was blocked by the user")
        if not person.started:
            raise Refused(403, "Forbidden: bot can't initiate conversation with a user")
        return person

    def _set_commands(self, params: dict[str, Any]) -> bool:
        scope = params.get("scope", {"type": "default"})
        if scope["type"] == "chat":
            self._reachable(scope["chat_id"]).commands = params["commands"]
        else:
            self.default_commands = params["commands"]
        return True

    def _send_message(self, params: dict[str, Any]) -> dict[str, Any]:
        person = self._reachable(params["chat_id"])
        check_text(params.get("text"))
        markup = params.get("reply_markup")
        if markup and "inline_keyboard" in markup:
            check_inline_keyboard(markup)
        message = ChatMessage(
            self._number("message"), True, params["text"], int(time.time()), markup
        )
        person.messages.append(message)
        return self._message_json(person, message)

    def _edit_message(self, params: dict[str, Any]) -> dict[str, Any]:
        person = self._reachable(params["chat_id"])
        message = next(
            (m for m in person.messages if m.from_bot and m.id == int(params["message_id"])), None
        )
        if message is None:
            raise Refused(400, "Bad Request: message to edit not found")
        check_text(params.get("text"))
        markup = params.get("reply_markup")
        if markup:
            check_inline_keyboard(markup)
        if (message.html, message.markup) == (params["text"], markup):
            raise Refused(
                400,
                "Bad Request: message is not modified: specified new message content and reply "
                "markup are exactly the same as a current content and reply markup of the message",
            )
        message.html, message.markup = params["text"], markup
        message.edits += 1
        return self._message_json(person, message)

    def _answer_query(self, params: dict[str, Any]) -> bool:
        owner = self._open_queries.pop(str(params["callback_query_id"]), None)
        if owner is None:
            raise Refused(
                400,
                "Bad Request: query is too old and response timeout expired or query ID is invalid",
            )
        text = params.get("text", "")
        if len(text) > MAX_TOAST:
            raise Refused(400, "Bad Request: MESSAGE_TOO_LONG")
        if text:
            self.people[owner].toasts.append(
                {"text": text, "alert": params.get("show_alert") in {True, "true", "True"}}
            )
        return True

    # HTTP

    def _take_fault(self, method: str) -> str | None:
        for fault in self.faults:
            if fault.method in {None, method}:
                fault.times -= 1
                if fault.times <= 0:
                    self.faults.remove(fault)
                return fault.kind
        return None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.match_info["token"] != self.token:
            return _refusal(Refused(401, "Unauthorized"))
        method = request.match_info["method"]
        params = {name: _decode(str(value)) for name, value in (await request.post()).items()}
        fault = self._take_fault(method)
        if fault == "lost_request":
            return _drop(request)
        if fault == "server_error":
            return _refusal(Refused(502, "Bad Gateway"))
        if fault == "too_many":
            return _refusal(Refused(429, "Too Many Requests: retry after 1", retry_after=1))
        try:
            result = await self.call(method, params)
        except Refused as refused:
            return _refusal(refused)
        if fault == "lost_answer":
            return _drop(request)
        if fault == "strange_answer":
            result = {"something": "new"}
        return web.json_response({"ok": True, "result": result})

    def routes(self) -> list[web.RouteDef]:
        return [web.post("/bot{token}/{method}", self.handle)]


def _decode(value: str) -> Any:
    """Objects and lists arrive as JSON text inside form fields. Everything else is text."""
    if value[:1] in {"{", "["}:
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _drop(request: web.Request) -> web.Response:
    if request.transport is not None:
        request.transport.abort()
    return web.Response()


def _refusal(refused: Refused) -> web.Response:
    body: dict[str, Any] = {
        "ok": False,
        "error_code": refused.code,
        "description": refused.description,
    }
    if refused.retry_after is not None:
        body["parameters"] = {"retry_after": refused.retry_after}
    return web.json_response(body, status=refused.code)
