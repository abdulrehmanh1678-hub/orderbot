"""What customers can do."""

from __future__ import annotations

from collections.abc import Callable

from aiogram import F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove, User

from orderbot.bot import customer_views as views
from orderbot.bot.callbacks import (
    Answer,
    Change,
    ChooseDay,
    ChooseFulfilment,
    ChooseTime,
    Confirm,
    Go,
    MyOrder,
    SetQuantity,
    ShowCategory,
    ShowItem,
)
from orderbot.bot.middleware import Reply
from orderbot.bot.outbox import Outbox
from orderbot.bot.views import button, keyboard
from orderbot.errors import ShopError
from orderbot.shop.checkout import Quote, QuoteChanged, Step
from orderbot.shop.customers import clean_address, clean_phone
from orderbot.shop.orders import AlreadyDone, Order, Status
from orderbot.shop.shop import Shop


class Typing(StatesGroup):
    address = State()
    phone = State()
    note = State()


# Text that isn't a command. A command typed in the middle of a question is still a command.
WORDS = F.text & ~F.text.startswith("/")


def customer_router(owner_ids: frozenset[int], outbox: Outbox) -> Router:
    router = Router(name="customer")

    def home(reply: Reply, shop: Shop, user: User) -> None:
        reply.show(views.home(shop, user.id, owner=user.id in owner_ids))

    def tell_owners(order: Order) -> None:
        for owner in owner_ids:
            outbox.card(owner, order.id)

    async def ask_next(
        reply: Reply, state: FSMContext, shop: Shop, user: User, step: Callable[[], Quote]
    ) -> None:
        """Take one step of the checkout, then show the question that comes after it."""
        try:
            quote = step()
        except ShopError as error:
            if isinstance(reply.event, Message):
                raise
            reply.toast(str(error), alert=True)
            reply.show(views.cart(shop, user.id))
            return
        reply.show(views.checkout(shop, user.id, quote))
        if quote.step is Step.ADDRESS:
            await state.set_state(Typing.address)
        elif quote.step is Step.PHONE:
            await state.set_state(Typing.phone)
            if shop.customers.get(user.id).phone is None:
                reply.say("Or share the number of this account.", views.phone_keyboard())

    # Commands

    @router.message(CommandStart())
    @router.message(Command("menu", "cart", "orders", "info", "cancel"))
    async def commands(
        message: Message, reply: Reply, shop: Shop, state: FSMContext, event_from_user: User
    ) -> None:
        await state.clear()
        user = event_from_user
        name = (message.text or "").split()[0].split("@")[0]
        if name == "/menu":
            reply.show(views.menu(shop, user.id))
        elif name == "/cart":
            reply.show(views.cart(shop, user.id))
        elif name == "/orders":
            reply.show(views.orders(shop, user.id))
        elif name == "/info":
            reply.show(views.info(shop, user.id))
        else:
            home(reply, shop, user)

    @router.message(Command("id"))
    async def own_id(message: Message, reply: Reply, event_from_user: User) -> None:
        reply.say(f"Your Telegram id is <code>{event_from_user.id}</code>.")

    # Looking around

    @router.callback_query(Go.filter())
    async def go(
        query: CallbackQuery,
        callback_data: Go,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
        event_from_user: User,
    ) -> None:
        user = event_from_user
        if callback_data.to == "menu":
            reply.show(views.menu(shop, user.id))
        elif callback_data.to == "cart":
            reply.show(views.cart(shop, user.id))
        elif callback_data.to == "empty_cart":
            shop.carts.clear(user.id)
            reply.show(views.cart(shop, user.id))
        elif callback_data.to == "orders":
            reply.show(views.orders(shop, user.id))
        elif callback_data.to == "info":
            reply.show(views.info(shop, user.id))
        elif callback_data.to == "forget":
            shop.customers.forget_details(user.id)
            reply.toast("Done. Your saved phone and address are gone.", alert=True)
            reply.show(views.info(shop, user.id))
        elif callback_data.to == "checkout":
            await ask_next(reply, state, shop, user, lambda: shop.checkout.begin(user.id))
        elif callback_data.to == "note":
            reply.show(views.ask_note(shop.checkout.quote(user.id)))
            await state.set_state(Typing.note)
        else:
            home(reply, shop, user)

    @router.callback_query(ShowCategory.filter())
    async def category(
        query: CallbackQuery,
        callback_data: ShowCategory,
        reply: Reply,
        shop: Shop,
        event_from_user: User,
    ) -> None:
        reply.show(views.category(shop, event_from_user.id, callback_data.id))

    @router.callback_query(ShowItem.filter())
    async def item(
        query: CallbackQuery,
        callback_data: ShowItem,
        reply: Reply,
        shop: Shop,
        event_from_user: User,
    ) -> None:
        reply.show(views.item(shop, event_from_user.id, callback_data.id, callback_data.options))

    @router.callback_query(SetQuantity.filter())
    async def set_quantity(
        query: CallbackQuery,
        callback_data: SetQuantity,
        reply: Reply,
        shop: Shop,
        event_from_user: User,
    ) -> None:
        customer_id, options = event_from_user.id, callback_data.options
        try:
            shop.carts.set(customer_id, callback_data.item, callback_data.to, options)
        except ShopError as error:
            reply.toast(str(error), alert=True)
        if callback_data.view == "cart":
            reply.show(views.cart(shop, customer_id))
        elif shop.catalog.item(callback_data.item).archived:
            reply.show(views.menu(shop, customer_id))
        else:
            reply.show(views.item(shop, customer_id, callback_data.item, options))

    # Checkout

    @router.callback_query(ChooseFulfilment.filter())
    async def fulfilment(
        query: CallbackQuery,
        callback_data: ChooseFulfilment,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
        event_from_user: User,
    ) -> None:
        user = event_from_user
        await ask_next(
            reply,
            state,
            shop,
            user,
            lambda: shop.checkout.choose_fulfilment(user.id, callback_data.kind),
        )

    @router.callback_query(ChooseDay.filter())
    async def day(query: CallbackQuery, callback_data: ChooseDay, reply: Reply, shop: Shop) -> None:
        reply.show(views.times(shop, callback_data.day))

    @router.callback_query(ChooseTime.filter())
    async def time(
        query: CallbackQuery,
        callback_data: ChooseTime,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
        event_from_user: User,
    ) -> None:
        user, at = event_from_user, callback_data.at

        def step() -> Quote:
            if at == 0:
                return shop.checkout.choose_asap(user.id)
            return shop.checkout.choose_slot(user.id, at)

        await ask_next(reply, state, shop, user, step)

    @router.callback_query(Change.filter())
    async def change(
        query: CallbackQuery,
        callback_data: Change,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
        event_from_user: User,
    ) -> None:
        user, step = event_from_user, Step(callback_data.step)
        await ask_next(reply, state, shop, user, lambda: shop.checkout.change(user.id, step))

    @router.callback_query(Answer.filter())
    async def saved_answer(
        query: CallbackQuery,
        callback_data: Answer,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
        event_from_user: User,
    ) -> None:
        user, checkout = event_from_user, shop.checkout
        saved = shop.customers.get(user.id)

        def step() -> Quote:
            if callback_data.use == "address" and saved.address:
                return checkout.set_address(user.id, saved.address)
            if callback_data.use == "phone" and saved.phone:
                return checkout.set_phone(user.id, saved.phone)
            if callback_data.use == "no_note":
                return checkout.set_note(user.id, None)
            return checkout.quote(user.id)

        await ask_next(reply, state, shop, user, step)

    @router.message(StateFilter(Typing.address), WORDS)
    async def typed_address(
        message: Message, reply: Reply, shop: Shop, state: FSMContext, event_from_user: User
    ) -> None:
        user, address = event_from_user, clean_address(message.text or "")
        await state.clear()
        await ask_next(
            reply, state, shop, user, lambda: shop.checkout.set_address(user.id, address)
        )

    @router.message(StateFilter(Typing.phone), WORDS)
    async def typed_phone(
        message: Message, reply: Reply, shop: Shop, state: FSMContext, event_from_user: User
    ) -> None:
        user, phone = event_from_user, clean_phone(message.text or "")
        await state.clear()
        reply.say("Thanks, I have your number.", ReplyKeyboardRemove())
        await ask_next(reply, state, shop, user, lambda: shop.checkout.set_phone(user.id, phone))

    @router.message(F.contact)
    async def shared_phone(
        message: Message, reply: Reply, shop: Shop, state: FSMContext, event_from_user: User
    ) -> None:
        user, contact = event_from_user, message.contact
        if contact is None or contact.user_id != user.id:
            raise ShopError("That's somebody else's contact. Please type your phone number.")
        # Telegram gives the whole number with its country code, but often without the plus, and
        # without it nobody can tap the number to call.
        phone = clean_phone("+" + contact.phone_number.lstrip("+ "))
        asked = await state.get_state() == Typing.phone.state
        await state.clear()
        shop.customers.save_phone(user.id, phone)
        reply.say("Thanks, I have your number.", ReplyKeyboardRemove())
        if asked:
            await ask_next(
                reply, state, shop, user, lambda: shop.checkout.set_phone(user.id, phone)
            )

    @router.message(StateFilter(Typing.note), WORDS)
    async def typed_note(
        message: Message, reply: Reply, shop: Shop, state: FSMContext, event_from_user: User
    ) -> None:
        user, note = event_from_user, message.text or ""
        quote = shop.checkout.set_note(user.id, note)
        await state.clear()
        await ask_next(reply, state, shop, user, lambda: quote)

    @router.callback_query(Confirm.filter())
    async def confirm(
        query: CallbackQuery,
        callback_data: Confirm,
        reply: Reply,
        shop: Shop,
        state: FSMContext,
        event_from_user: User,
    ) -> None:
        user = event_from_user
        try:
            placed = shop.checkout.confirm(user.id, callback_data.nonce, callback_data.seen)
        except QuoteChanged as error:
            reply.toast(str(error), alert=True)
            await ask_next(reply, state, shop, user, lambda: shop.checkout.quote(user.id))
            return
        except ShopError as error:
            reply.toast(str(error), alert=True)
            reply.show(views.cart(shop, user.id))
            return
        order = placed.order
        if not placed.is_new:
            reply.toast(f"This is already order #{order.id}.")
            reply.show(views.order_view(shop, order))
            return
        reply.toast("Order placed")
        total = shop.money.format(order.totals.total)
        reply.show(
            (
                f"Thank you! Order #{order.id} for {total} is with the kitchen.\n\n"
                "You'll get a message here as soon as they answer.",
                keyboard([button("See the order", MyOrder(id=order.id))]),
            )
        )
        tell_owners(order)

    # Past and running orders

    @router.callback_query(MyOrder.filter())
    async def my_order(
        query: CallbackQuery,
        callback_data: MyOrder,
        reply: Reply,
        shop: Shop,
        event_from_user: User,
    ) -> None:
        user, act = event_from_user, callback_data.act
        order = shop.orders.get_own(callback_data.id, user.id)
        if act == "cancel" and order.status is Status.PLACED:
            reply.show(views.confirm_cancel(order))
        elif act == "cancel_yes":
            try:
                if order.status not in {Status.PLACED, Status.CANCELLED}:
                    raise ShopError(
                        f"The kitchen has already answered. Please call {shop.info.phone}."
                    )
                order = shop.orders.move(order.id, Status.CANCELLED, actor_id=user.id)
            except AlreadyDone:
                pass
            except ShopError as error:
                reply.toast(str(error), alert=True)
            else:
                for owner in owner_ids:
                    outbox.card(owner, order.id)
                    outbox.send(owner, f"The customer cancelled order #{order.id}.")
            reply.show(views.order_view(shop, order))
        elif act == "again" and order.status.finished:
            missing = shop.orders.order_again(order)
            if missing:
                reply.toast(f"Not all of this is available now: {', '.join(missing)}.", alert=True)
            reply.show(views.cart(shop, user.id))
        else:
            reply.show(views.order_view(shop, order))

    # Anything else

    @router.message(StateFilter(Typing))
    async def not_an_answer(message: Message, reply: Reply) -> None:
        reply.say("Please type your answer as text, or send /cancel.")

    @router.message()
    async def anything(message: Message, reply: Reply, shop: Shop, event_from_user: User) -> None:
        if (message.text or "").startswith("/"):
            reply.say("I don't know that command. These buttons cover everything I can do.")
        home(reply, shop, event_from_user)

    @router.callback_query()
    async def old_button(
        query: CallbackQuery, reply: Reply, shop: Shop, event_from_user: User
    ) -> None:
        reply.toast("That button doesn't work any more.")
        home(reply, shop, event_from_user)

    return router
