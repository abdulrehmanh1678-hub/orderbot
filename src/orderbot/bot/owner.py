"""What owners can do. Everything here is behind one check of who is asking."""

from __future__ import annotations

from datetime import date
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, User

from orderbot.bot import customer_views
from orderbot.bot import owner_views as views
from orderbot.bot.callbacks import (
    Admin,
    EditCategory,
    EditGroup,
    EditHours,
    EditItem,
    ExpectAt,
    GiveReason,
    MoveOrder,
    MyOrder,
    OwnerOrder,
    RemoveDayOff,
    ShowReport,
)
from orderbot.bot.customer import WORDS
from orderbot.bot.middleware import Reply
from orderbot.bot.outbox import Outbox
from orderbot.bot.views import STATUS_WORDS, button, keyboard
from orderbot.errors import ShopError
from orderbot.shop.choices import EXTRAS, PICK_ANY, PICK_ONE, parse_options
from orderbot.shop.hours import DAY_NAMES, parse_spans, spans_text
from orderbot.shop.orders import AlreadyDone, Order, Status
from orderbot.shop.shop import Shop

MAX_REASON = 200
OWNER_COMMANDS = [
    ("admin", "Owner's panel"),
    ("open", "Open orders"),
    ("today", "Today's totals"),
    ("start", "Customer view"),
]


class Asking(StatesGroup):
    reason = State()
    category_name = State()
    new_category = State()
    new_item_name = State()
    new_item_price = State()
    item_price = State()
    item_stock = State()
    item_name = State()
    item_description = State()
    choice_name = State()
    choice_options = State()
    hours = State()
    day_off = State()


ITEM_QUESTIONS = {
    "price": (Asking.item_price, "What is the new price of {}? Send a number, like 9.50."),
    "stock": (
        Asking.item_stock,
        "How many portions of {} are left? Send a number, or the words no limit.",
    ),
    "name": (Asking.item_name, "What is the new name of {}?"),
    "description": (Asking.item_description, "Send the new description of {}."),
}


def _back(to: CallbackData) -> InlineKeyboardMarkup:
    return keyboard([button("Back", to)])


def owner_router(owner_ids: frozenset[int], outbox: Outbox) -> Router:
    router = Router(name="owner")
    router.message.filter(F.from_user.id.in_(owner_ids))
    router.callback_query.filter(F.from_user.id.in_(owner_ids))

    def show_order(reply: Reply, shop: Shop, order: Order) -> None:
        own_card = shop.db.value(
            "SELECT message_id FROM cards WHERE order_id = ? AND chat_id = ?",
            order.id,
            reply.chat_id,
        )
        in_list = own_card is None or own_card != reply.tapped_message
        reply.show(views.order_card(shop, order, in_list=in_list))

    def tell_everyone(order: Order, news: str) -> None:
        """Tell the customer, and bring every owner's card up to date."""
        see = keyboard([button("See the order", MyOrder(id=order.id))])
        outbox.send(order.customer_id, news, see)
        for owner in owner_ids:
            outbox.card(owner, order.id)

    def move(
        reply: Reply,
        shop: Shop,
        order_id: int,
        target: Status,
        *,
        reason: str | None = None,
        minutes: int | None = None,
    ) -> None:
        """Change an order's stage, tell the customer once, and refresh every owner's card."""
        try:
            order = shop.orders.move(
                order_id,
                target,
                actor_id=reply.chat_id,
                reason=reason,
                ready_in_minutes=minutes,
            )
        except AlreadyDone as error:
            reply.toast(str(error))
        except ShopError as error:
            reply.toast(str(error), alert=True)
        else:
            tell_everyone(order, customer_views.status_notice(shop, order))
            reply.toast(f"Order #{order.id}: {STATUS_WORDS[order.status]}.")
        if reply.tapped_message is not None:
            show_order(reply, shop, shop.orders.get(order_id))

    # Commands

    @router.message(Command("admin"))
    async def admin(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        await state.clear()
        reply.show(views.panel(shop))

    @router.message(Command("open"))
    async def open_orders(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        await state.clear()
        reply.show(views.open_orders(shop))

    @router.message(Command("today"))
    async def today(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        await state.clear()
        reply.show(views.report(shop, shop.schedule.today().toordinal()))

    @router.message(CommandStart())
    async def start(
        message: Message, reply: Reply, shop: Shop, state: FSMContext, event_from_user: User
    ) -> None:
        """An owner's first /start is what allows the bot to write to them, so catch them up."""
        await state.clear()
        reply.show(customer_views.home(shop, event_from_user.id, owner=True))
        outbox.commands(reply.chat_id, OWNER_COMMANDS)
        for order in shop.orders.open():
            if not shop.db.value(
                "SELECT 1 FROM cards WHERE order_id = ? AND chat_id = ?", order.id, reply.chat_id
            ):
                outbox.card(reply.chat_id, order.id)

    @router.callback_query(Admin.filter())
    async def panel(
        query: CallbackQuery, callback_data: Admin, reply: Reply, shop: Shop, state: FSMContext
    ) -> None:
        to = callback_data.to
        if to == "orders":
            reply.show(views.open_orders(shop))
        elif to == "menu":
            reply.show(views.edit_menu(shop))
        elif to == "hours":
            reply.show(views.hours(shop))
        elif to in {"pause", "resume"}:
            shop.schedule.set_paused(to == "pause")
            reply.toast("Orders are paused." if to == "pause" else "Taking orders again.")
            reply.show(views.panel(shop))
        elif to == "new_category":
            reply.show(("What should the new section be called?", _back(Admin(to="menu"))))
            await state.set_state(Asking.new_category)
        elif to == "day_off":
            reply.show(
                (
                    "Which day are you closed? Send it as year-month-day, like "
                    f"{shop.schedule.today().year + 1}-01-01.",
                    _back(Admin(to="hours")),
                )
            )
            await state.set_state(Asking.day_off)
        else:
            reply.show(views.panel(shop))

    # Orders

    @router.callback_query(OwnerOrder.filter())
    async def order(
        query: CallbackQuery,
        callback_data: OwnerOrder,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
    ) -> None:
        order, act = shop.orders.get(callback_data.id), callback_data.act
        if act == "accept" and order.can_become(Status.ACCEPTED):
            reply.show(views.ask_ready_time(order))
        elif act == "time" and order.status in {Status.ACCEPTED, Status.PREPARING}:
            reply.show(views.ask_new_time(shop, order))
        elif act in {Status.REJECTED, Status.CANCELLED} and order.can_become(Status(act)):
            reply.show(views.ask_reason(order, Status(act)))
            await state.set_state(Asking.reason)
            await state.set_data({"order": order.id, "to": act})
        else:
            if act != "view":
                reply.toast(f"Order #{order.id} is {STATUS_WORDS[order.status]} now.")
            show_order(reply, shop, order)

    @router.callback_query(MoveOrder.filter())
    async def move_order(
        query: CallbackQuery, callback_data: MoveOrder, reply: Reply, shop: Shop
    ) -> None:
        target = Status(callback_data.to)
        move(reply, shop, callback_data.id, target, minutes=callback_data.minutes or None)

    @router.callback_query(ExpectAt.filter())
    async def new_time(
        query: CallbackQuery, callback_data: ExpectAt, reply: Reply, shop: Shop
    ) -> None:
        try:
            order = shop.orders.expect_at(
                callback_data.id, callback_data.at, actor_id=reply.chat_id
            )
        except AlreadyDone as error:
            reply.toast(str(error))
        except ShopError as error:
            reply.toast(str(error), alert=True)
        else:
            tell_everyone(order, customer_views.new_time_notice(shop, order))
            reply.toast("The customer knows.")
        show_order(reply, shop, shop.orders.get(callback_data.id))

    @router.callback_query(GiveReason.filter())
    async def give_reason(
        query: CallbackQuery, callback_data: GiveReason, reply: Reply, shop: Shop
    ) -> None:
        reason = views.REASONS[callback_data.reason]
        move(reply, shop, callback_data.id, Status(callback_data.to), reason=reason)

    @router.message(StateFilter(Asking.reason), WORDS)
    async def typed_reason(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        reason = " ".join((message.text or "").split())
        if len(reason) > MAX_REASON:
            raise ShopError(f"Keep the reason under {MAX_REASON} characters, please.")
        data = await state.get_data()
        await state.clear()
        move(reply, shop, data["order"], Status(data["to"]), reason=reason)

    # The menu

    @router.callback_query(EditCategory.filter())
    async def edit_category(
        query: CallbackQuery,
        callback_data: EditCategory,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
    ) -> None:
        category_id, act = callback_data.id, callback_data.act
        section = shop.catalog.category(category_id)
        if act == "remove":
            shop.catalog.remove_category(category_id)
            reply.toast(f"{section.name} is gone.")
            reply.show(views.edit_menu(shop))
        elif act in {"add", "rename"}:
            question = "What is the new item called?"
            if act == "rename":
                question = "What should this section be called?"
            reply.show((question, _back(EditCategory(id=category_id))))
            await state.set_state(Asking.new_item_name if act == "add" else Asking.category_name)
            await state.set_data({"category": category_id})
        else:
            reply.show(views.edit_category(shop, category_id))

    @router.message(StateFilter(Asking.new_category), WORDS)
    async def new_category(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        section = shop.catalog.add_category(message.text or "")
        await state.clear()
        reply.show(views.edit_category(shop, section.id))

    @router.message(StateFilter(Asking.category_name), WORDS)
    async def rename_category(
        message: Message, reply: Reply, shop: Shop, state: FSMContext
    ) -> None:
        category_id = (await state.get_data())["category"]
        shop.catalog.rename_category(category_id, message.text or "")
        await state.clear()
        reply.show(views.edit_category(shop, category_id))

    @router.message(StateFilter(Asking.new_item_name), WORDS)
    async def new_item_name(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        name = shop.catalog.check_name(message.text or "")
        await state.set_state(Asking.new_item_price)
        await state.update_data(name=name)
        category_id = (await state.get_data())["category"]
        reply.show(
            ("What does it cost? Send a number, like 9.50.", _back(EditCategory(id=category_id)))
        )

    @router.message(StateFilter(Asking.new_item_price), WORDS)
    async def new_item_price(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        data = await state.get_data()
        price = shop.money.parse(message.text or "")
        item = shop.catalog.add_item(data["category"], data["name"], price)
        await state.clear()
        reply.show(views.edit_item(shop, item.id))

    @router.callback_query(EditItem.filter())
    async def edit_item(
        query: CallbackQuery, callback_data: EditItem, reply: Reply, shop: Shop, state: FSMContext
    ) -> None:
        item, act = shop.catalog.live_item(callback_data.id), callback_data.act
        if act in ITEM_QUESTIONS:
            asking, question = ITEM_QUESTIONS[act]
            reply.show((question.format(escape(item.name)), _back(EditItem(id=item.id))))
            await state.set_state(asking)
            await state.set_data({"item": item.id})
        elif act == "choices":
            reply.show(views.edit_choices(shop, item.id))
        elif act == "add_choice":
            question = f"What is there to choose for {escape(item.name)}? For example: Size"
            reply.show((question, _back(EditItem(id=item.id, act="choices"))))
            await state.set_state(Asking.choice_name)
            await state.set_data({"item": item.id})
        elif act == "add_extras":
            question = views.ask_options(shop, EXTRAS)
            reply.show((question, _back(EditItem(id=item.id, act="choices"))))
            await state.set_state(Asking.choice_options)
            await state.set_data({"item": item.id, "name": EXTRAS, "pick": PICK_ANY})
        elif act == "remove":
            reply.show(views.confirm_remove_item(shop, item.id))
        elif act == "remove_yes":
            shop.catalog.archive_item(item.id)
            reply.toast(f"{item.name} is off the menu.")
            reply.show(views.edit_category(shop, item.category_id))
        else:
            if act in {"sold_out", "back"}:
                shop.catalog.set_available(item.id, act == "back")
            reply.show(views.edit_item(shop, item.id))

    @router.message(
        StateFilter(
            Asking.item_price, Asking.item_stock, Asking.item_name, Asking.item_description
        ),
        WORDS,
    )
    async def item_answer(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        text, asked = message.text or "", await state.get_state()
        item = shop.catalog.live_item((await state.get_data())["item"])
        if asked == Asking.item_price.state:
            shop.catalog.set_price(item.id, shop.money.parse(text))
        elif asked == Asking.item_stock.state:
            shop.catalog.set_stock(item.id, text)
        elif asked == Asking.item_name.state:
            shop.catalog.rename_item(item.id, text)
        else:
            shop.catalog.describe_item(item.id, text)
        await state.clear()
        reply.show(views.edit_item(shop, item.id))

    @router.callback_query(EditGroup.filter())
    async def edit_group(
        query: CallbackQuery, callback_data: EditGroup, reply: Reply, shop: Shop, state: FSMContext
    ) -> None:
        group, act = shop.choices.group(callback_data.id), callback_data.act
        if act == "change":
            question = views.ask_options(shop, group.name, group)
            reply.show((question, _back(EditGroup(id=group.id))))
            await state.set_state(Asking.choice_options)
            await state.set_data({"group": group.id})
        elif act == "remove":
            shop.choices.remove(group.id)
            reply.toast(f"{group.name} is gone.")
            reply.show(views.edit_choices(shop, group.item_id))
        else:
            reply.show(views.edit_group(shop, group))

    @router.message(StateFilter(Asking.choice_name), WORDS)
    async def choice_name(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        item_id = (await state.get_data())["item"]
        name = shop.choices.check_name(item_id, message.text or "")
        await state.set_state(Asking.choice_options)
        await state.update_data(name=name, pick=PICK_ONE)
        back = _back(EditItem(id=item_id, act="choices"))
        reply.show((views.ask_options(shop, name), back))

    @router.message(StateFilter(Asking.choice_options), WORDS)
    async def choice_options(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        data = await state.get_data()
        options = parse_options(message.text or "", shop.money)
        if "group" in data:
            shop.choices.set_options(data["group"], options)
            group_id = data["group"]
        else:
            group_id = shop.choices.add(data["item"], data["name"], data["pick"], options).id
        await state.clear()
        reply.show(views.edit_group(shop, shop.choices.group(group_id)))

    # Hours

    @router.callback_query(EditHours.filter())
    async def edit_hours(
        query: CallbackQuery,
        callback_data: EditHours,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
    ) -> None:
        day = callback_data.weekday
        now = spans_text(shop.schedule.week()[day])
        reply.show(
            (
                f"When are you open on {DAY_NAMES[day]}? It's {now} now.\n\n"
                "Send hours like 11:00-21:00, or 11:00-14:00, 17:00-22:00, or the word closed.",
                _back(Admin(to="hours")),
            )
        )
        await state.set_state(Asking.hours)
        await state.set_data({"weekday": day})

    @router.message(StateFilter(Asking.hours), WORDS)
    async def new_hours(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        weekday = (await state.get_data())["weekday"]
        shop.schedule.set_day(weekday, parse_spans(message.text or ""))
        await state.clear()
        reply.show(views.hours(shop))

    @router.message(StateFilter(Asking.day_off), WORDS)
    async def new_day_off(message: Message, reply: Reply, shop: Shop, state: FSMContext) -> None:
        shop.schedule.add_day_off(message.text or "")
        await state.clear()
        reply.show(views.hours(shop))

    @router.callback_query(RemoveDayOff.filter())
    async def remove_day_off(
        query: CallbackQuery, callback_data: RemoveDayOff, reply: Reply, shop: Shop
    ) -> None:
        shop.schedule.remove_day_off(date.fromordinal(callback_data.day))
        reply.show(views.hours(shop))

    # Totals

    @router.callback_query(ShowReport.filter())
    async def report(
        query: CallbackQuery, callback_data: ShowReport, reply: Reply, shop: Shop
    ) -> None:
        reply.show(views.report(shop, callback_data.day))

    @router.message(StateFilter(Asking), ~F.text)
    async def not_an_answer(message: Message, reply: Reply) -> None:
        reply.say("Please type your answer as text, or send /cancel.")

    return router
