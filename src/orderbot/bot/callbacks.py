"""What each button carries.

A quantity button carries the quantity it leads to ("make it 3") and an order button carries the
stage it leads to ("accepted"), never a step such as "one more" or "next". That way a tap that
arrives twice, or late, can't change anything twice.
"""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData


class Go(CallbackData, prefix="go"):
    to: str


class ShowCategory(CallbackData, prefix="cat"):
    id: int


class ShowItem(CallbackData, prefix="item"):
    """``options`` is the combination on the screen, so tapping an option twice changes nothing."""

    id: int
    options: str = ""


class SetQuantity(CallbackData, prefix="qty"):
    item: int
    to: int
    view: str
    options: str = ""


class ChooseFulfilment(CallbackData, prefix="ful"):
    kind: str


class ChooseDay(CallbackData, prefix="day"):
    day: int


class ChooseTime(CallbackData, prefix="time"):
    """``at`` is a Unix time, or 0 for as soon as possible."""

    at: int


class Answer(CallbackData, prefix="ans"):
    """A shortcut for a typed answer: ``address``, ``phone`` or ``no_note``."""

    use: str


class Change(CallbackData, prefix="chg"):
    step: str


class Confirm(CallbackData, prefix="ok"):
    nonce: str
    seen: str


class MyOrder(CallbackData, prefix="my"):
    id: int
    act: str = "view"


# For owners


class Admin(CallbackData, prefix="adm"):
    to: str


class OwnerOrder(CallbackData, prefix="ord"):
    id: int
    act: str = "view"


class MoveOrder(CallbackData, prefix="move"):
    id: int
    to: str
    minutes: int = 0


class ExpectAt(CallbackData, prefix="late"):
    """``at`` is a Unix time, so a second tap asks for the same time again."""

    id: int
    at: int


class GiveReason(CallbackData, prefix="why"):
    id: int
    to: str
    reason: int


class EditCategory(CallbackData, prefix="ecat"):
    id: int
    act: str = "view"


class EditItem(CallbackData, prefix="eitm"):
    id: int
    act: str = "view"


class EditGroup(CallbackData, prefix="egrp"):
    id: int
    act: str = "view"


class EditHours(CallbackData, prefix="hrs"):
    weekday: int


class RemoveDayOff(CallbackData, prefix="off"):
    day: int


class ShowReport(CallbackData, prefix="rep"):
    day: int
