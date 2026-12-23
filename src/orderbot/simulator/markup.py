"""The rules Telegram applies to message text and keyboards, for the parts the bot uses."""

from __future__ import annotations

import re
from html import unescape
from typing import Any

MAX_TEXT = 4096
MAX_CALLBACK_DATA = 64
MAX_BUTTONS = 100
TAGS = {"b", "strong", "i", "em", "u", "s", "code", "pre", "a", "blockquote", "tg-spoiler"}
_TAG = re.compile(r'<(/?)([a-z-]+)(?: href="([^"<>]*)")?>')


class Refused(Exception):
    """An error answer, with the code and text Telegram would send."""

    def __init__(self, code: int, description: str, retry_after: int | None = None) -> None:
        super().__init__(description)
        self.code = code
        self.description = description
        self.retry_after = retry_after


def _bad(description: str) -> Refused:
    return Refused(400, f"Bad Request: {description}")


def plain_text(html: str) -> str:
    """The text a person reads. Refuses markup that Telegram would refuse."""
    stack: list[str] = []
    out = []
    position = 0
    while (start := html.find("<", position)) != -1:
        out.append(html[position:start])
        match = _TAG.match(html, start)
        if (
            match is None
            or match[2] not in TAGS
            or (match[3] is not None) != (match[2] == "a" and not match[1])
        ):
            raise _bad(f"can't parse entities: Unsupported start tag at byte offset {start}")
        if not match[1]:
            stack.append(match[2])
        elif not stack or stack.pop() != match[2]:
            raise _bad(f"can't parse entities: Unexpected end tag at byte offset {start}")
        position = match.end()
    if stack:
        raise _bad(f"can't parse entities: Can't find end tag corresponding to \"{stack[-1]}\"")
    out.append(html[position:])
    return unescape("".join(out))


def check_text(html: Any) -> str:
    if not isinstance(html, str):
        raise _bad("message text is empty")
    text = plain_text(html)
    if not text.strip():
        raise _bad("message text is empty")
    if len(text) > MAX_TEXT:
        raise _bad("message is too long")
    return text


def check_inline_keyboard(markup: dict[str, Any]) -> None:
    buttons = [button for row in markup["inline_keyboard"] for button in row]
    if len(buttons) > MAX_BUTTONS:
        raise _bad("reply markup is too long")
    for button in buttons:
        if not str(button.get("text", "")).strip():
            raise _bad("text buttons are unallowed in the inline keyboard")
        if not 1 <= len(str(button.get("callback_data", "")).encode()) <= MAX_CALLBACK_DATA:
            raise _bad("BUTTON_DATA_INVALID")
