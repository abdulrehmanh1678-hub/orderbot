"""What customers see."""

from __future__ import annotations

from html import escape

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from orderbot.bot.callbacks import (
    Admin,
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
from orderbot.bot.outbox import Screen
from orderbot.bot.views import (
    STATUS_WORDS,
    Row,
    button,
    food_text,
    grid,
    keyboard,
    order_food_text,
    order_time_text,
    totals_text,
)
from orderbot.shop.carts import most_of
from orderbot.shop.checkout import Quote, Step
from orderbot.shop.hours import DAY_NAMES, spans_text
from orderbot.shop.orders import Order, Status
from orderbot.shop.shop import Shop

HOME = Go(to="home")
CART = Go(to="cart")
MENU = Go(to="menu")


def cart_button(shop: Shop, customer_id: int) -> Row:
    cart = shop.carts.get(customer_id)
    if not cart.lines:
        return []
    return [button(f"Cart: {cart.count} for {shop.money.format(cart.subtotal)}", CART)]


def open_text(shop: Shop) -> str:
    if shop.schedule.paused:
        return "We aren't taking orders right now."
    if shop.schedule.is_open():
        return "We're open now."
    opening = shop.schedule.next_opening()
    if opening is None:
        return "We're closed."
    return f"We're closed now and open {shop.schedule.time_text(opening)}."


def home(shop: Shop, customer_id: int, *, owner: bool) -> Screen:
    lines = [f"<b>{escape(shop.info.name)}</b>"]
    if shop.info.about:
        lines.append(escape(shop.info.about))
    lines += ["", open_text(shop)]
    return "\n".join(lines), keyboard(
        [button("See the menu", MENU)],
        cart_button(shop, customer_id),
        [button("My orders", Go(to="orders")), button("Hours and address", Go(to="info"))],
        [button("Owner's panel", Admin(to="home"))] if owner else [],
    )


def info(shop: Shop, customer_id: int) -> Screen:
    week = shop.schedule.week()
    lines = [
        f"<b>{escape(shop.info.name)}</b>",
        escape(shop.info.address),
        f"Phone: {escape(shop.info.phone)}",
        "",
        open_text(shop),
        "",
    ]
    lines += [f"{name}: {spans_text(week[day])}" for day, name in enumerate(DAY_NAMES)]
    days_off = shop.schedule.days_off()
    if days_off:
        lines += ["", "Closed on " + ", ".join(shop.schedule.day_text(day) for day in days_off)]
    lines += ["", "You pay when you pick up or when we deliver."]
    saved = shop.customers.get(customer_id)
    return "\n".join(lines), keyboard(
        [button("Forget my phone and address", Go(to="forget"))]
        if saved.phone or saved.address
        else [],
        [button("Back", HOME)],
    )


def menu(shop: Shop, customer_id: int) -> Screen:
    sections = [
        category for category in shop.catalog.categories() if shop.catalog.items(category.id)
    ]
    text = "What would you like?" if sections else "The menu is empty at the moment."
    return text, keyboard(
        *grid([button(c.name, ShowCategory(id=c.id)) for c in sections], 2),
        cart_button(shop, customer_id),
        [button("Back", HOME)],
    )


def category(shop: Shop, customer_id: int, category_id: int) -> Screen:
    section = shop.catalog.category(category_id)
    rows = []
    for item in shop.catalog.items(category_id):
        price = shop.money.format(item.price) if item.orderable else "sold out"
        have = shop.carts.quantity(customer_id, item.id)
        prefix = f"{have} × " if have else ""
        rows.append([button(f"{prefix}{item.name}  {price}", ShowItem(id=item.id))])
    return f"<b>{escape(section.name)}</b>", keyboard(
        *rows, cart_button(shop, customer_id), [button("Back to the menu", MENU)]
    )


def item(shop: Shop, customer_id: int, item_id: int) -> Screen:
    dish = shop.catalog.live_item(item_id)
    have = shop.carts.quantity(customer_id, item_id)
    lines = [f"<b>{escape(dish.name)}</b>  {shop.money.format(dish.price)}"]
    if dish.description:
        lines.append(escape(dish.description))
    if not dish.orderable:
        lines += ["", "Sold out for now."]
    elif dish.stock is not None and dish.stock <= 5:
        lines += ["", f"Only {dish.stock} left."]
    if have:
        lines += ["", f"In your cart: {have} for {shop.money.format(dish.price * have)}"]
    return "\n".join(lines), keyboard(
        quantity_row(shop, item_id, have, "item"),
        cart_button(shop, customer_id),
        [button("Back", ShowCategory(id=dish.category_id))],
    )


def quantity_row(shop: Shop, item_id: int, have: int, view: str) -> Row:
    dish = shop.catalog.item(item_id)
    row = []
    if have:
        row.append(button("−", SetQuantity(item=item_id, to=have - 1, view=view)))
    if have < most_of(dish):
        label = "+" if have else "Add to cart"
        row.append(button(label, SetQuantity(item=item_id, to=have + 1, view=view)))
    return row


def cart(shop: Shop, customer_id: int) -> Screen:
    contents = shop.carts.get(customer_id)
    if not contents.lines:
        return "Your cart is empty.", keyboard(
            [button("See the menu", MENU)], [button("Back", HOME)]
        )
    text = ["<b>Your cart</b>", ""]
    rows: list[Row] = []
    for line in contents.lines:
        total = shop.money.format(line.total)
        text.append(f"{line.quantity} × {escape(line.item.name)}  {total}")
        if line.problem:
            text.append(f"<i>This one is {line.problem}. Please take it out or order fewer.</i>")
        minus, *plus = quantity_row(shop, line.item.id, line.quantity, "cart")
        rows.append(
            [
                minus,
                button(f"{line.quantity} × {line.item.name}"[:40], ShowItem(id=line.item.id)),
                *plus,
            ]
        )
    text += ["", f"<b>{shop.money.format(contents.subtotal)}</b>"]
    if shop.rules.tax_basis_points or shop.rules.delivery_fee:
        text.append("Tax and delivery are added at the next step.")
    if not contents.problems:
        rows.append([button("Check out", Go(to="checkout"))])
    rows += [
        [button("Add more", MENU), button("Empty the cart", Go(to="empty_cart"))],
        [button("Back", HOME)],
    ]
    return "\n".join(text), keyboard(*rows)


# Checkout


def checkout(shop: Shop, customer_id: int, quote: Quote) -> Screen:
    """The next question, or the whole order when there is nothing left to ask."""
    if quote.step is Step.FULFILMENT:
        return _ask_fulfilment(shop)
    if quote.step is Step.ADDRESS:
        saved = shop.customers.get(customer_id).address
        text = "Where should we deliver? Type the full address and send it."
        return _ask_text(text, saved, "address")
    if quote.step is Step.TIME:
        return _ask_time(shop, quote)
    if quote.step is Step.PHONE:
        saved = shop.customers.get(customer_id).phone
        return _ask_text(
            "Which phone number can we call about this order? Type it and send it.", saved, "phone"
        )
    return _review(shop, quote)


_BACK_TO_CART = [button("Back to the cart", CART)]


def _ask_fulfilment(shop: Shop) -> Screen:
    rules, money = shop.rules, shop.money.format
    text = ["Pickup or delivery?", "", f"Pickup is at {escape(shop.info.address)}."]
    fee = f"costs {money(rules.delivery_fee)}" if rules.delivery_fee else "is free"
    delivery = f"Delivery {fee}"
    if rules.free_delivery_over is not None and rules.delivery_fee:
        delivery += f", and is free from {money(rules.free_delivery_over)} of food"
    if rules.delivery_minimum:
        delivery += f". It starts at {money(rules.delivery_minimum)} of food"
    text.append(delivery + ".")
    return "\n".join(text), keyboard(
        [
            button("Pickup", ChooseFulfilment(kind="pickup")),
            button("Delivery", ChooseFulfilment(kind="delivery")),
        ],
        _BACK_TO_CART,
    )


def _ask_text(question: str, saved: str | None, use: str) -> Screen:
    if saved is None:
        return question, keyboard(_BACK_TO_CART)
    short = saved if len(saved) <= 40 else saved[:39] + "…"
    return (
        f"{question}\n\nLast time you used: {escape(saved)}",
        keyboard([button(f"Use {short}", Answer(use=use))], _BACK_TO_CART),
    )


def _ask_time(shop: Shop, quote: Quote) -> Screen:
    what = "deliver" if quote.draft.delivery else "have it ready"
    rows = []
    if shop.schedule.asap_possible():
        minutes = shop.options.prep_minutes
        rows.append([button(f"As soon as possible ({minutes} min or more)", ChooseTime(at=0))])
    rows += grid(
        [
            button(shop.schedule.day_text(day).capitalize(), ChooseDay(day=day.toordinal()))
            for day in shop.schedule.slot_days()
        ],
        2,
    )
    return f"When should we {what}?", keyboard(*rows, _BACK_TO_CART)


def times(shop: Shop, day_number: int) -> Screen:
    for day, slots in shop.schedule.slot_days().items():
        if day.toordinal() == day_number:
            choices = [
                button(f"{shop.schedule.local(slot):%H:%M}", ChooseTime(at=int(slot.timestamp())))
                for slot in slots
            ]
            return f"What time {shop.schedule.day_text(day)}?", keyboard(
                *grid(choices, 4), [button("Another day", Change(step=Step.TIME))]
            )
    return "There are no times left on that day.", keyboard(
        [button("Another day", Change(step=Step.TIME))]
    )


def _review(shop: Shop, quote: Quote) -> Screen:
    draft = quote.draft
    when = "as soon as possible"
    if draft.due_at is not None:
        when = shop.schedule.time_text(draft.due_at)
    place = (
        f"Delivery to {escape(draft.address or '')}"
        if draft.delivery
        else f"Pickup at {escape(shop.info.address)}"
    )
    text = [
        "<b>Please check your order</b>",
        "",
        food_text(shop, ((li.quantity, li.item.name, li.total) for li in quote.cart.lines)),
        "",
        totals_text(shop, quote.totals, delivery=draft.delivery),
        "",
        place,
        f"When: {when}",
        f"Phone: {escape(draft.phone or '')}",
    ]
    if draft.note:
        text.append(f"Note: {escape(draft.note)}")
    text += ["", f"You pay when {'we deliver' if draft.delivery else 'you pick up'}."]
    total = shop.money.format(quote.totals.total)
    change = [button("Change time", Change(step=Step.TIME))]
    if draft.delivery:
        change.append(button("Change address", Change(step=Step.ADDRESS)))
    if shop.options.pickup and shop.options.delivery:
        other = "Pick up instead" if draft.delivery else "Deliver instead"
        kind = "pickup" if draft.delivery else "delivery"
        change.append(button(other, ChooseFulfilment(kind=kind)))
    change.append(button("Change phone", Change(step=Step.PHONE)))
    return "\n".join(text), keyboard(
        [button(f"Place order for {total}", Confirm(nonce=draft.nonce, seen=quote.fingerprint))],
        [button("Change the note" if draft.note else "Add a note", Go(to="note"))],
        *grid(change, 2),
        _BACK_TO_CART,
    )


def ask_note(quote: Quote) -> Screen:
    text = "Anything the kitchen should know? Type it and send it."
    if quote.draft.note:
        text += f"\n\nYour note now: {escape(quote.draft.note)}"
    return text, keyboard(
        [button("No note", Answer(use="no_note"))],
        [button("Back to the order", Go(to="checkout"))],
    )


def phone_keyboard() -> ReplyKeyboardMarkup:
    share = KeyboardButton(text="Share my phone number", request_contact=True)
    return ReplyKeyboardMarkup(keyboard=[[share]], resize_keyboard=True, one_time_keyboard=True)


# Orders


def orders(shop: Shop, customer_id: int) -> Screen:
    recent = shop.orders.recent(customer_id)
    if not recent:
        return "You haven't ordered yet.", keyboard(
            [button("See the menu", MENU)], [button("Back", HOME)]
        )
    rows = [
        [
            button(
                f"#{order.id}  {shop.money.format(order.totals.total)}  "
                f"{STATUS_WORDS[order.status]}",
                MyOrder(id=order.id),
            )
        ]
        for order in recent
    ]
    return "<b>Your orders</b>", keyboard(*rows, [button("Back", HOME)])


def order_view(shop: Shop, order: Order) -> Screen:
    text = [
        f"<b>Order #{order.id}</b>: {STATUS_WORDS[order.status]}",
        "",
        order_food_text(shop, order),
        "",
        totals_text(shop, order.totals, delivery=order.delivery),
        "",
        f"Delivery to {escape(order.address or '')}"
        if order.delivery
        else f"Pickup at {escape(shop.info.address)}",
    ]
    if not order.status.finished:
        text.append(f"When: {order_time_text(shop, order)}")
    if order.note:
        text.append(f"Note: {escape(order.note)}")
    if order.reason:
        text.append(f"Reason: {escape(order.reason)}")
    rows: list[Row] = []
    if order.status is Status.PLACED:
        rows.append([button("Cancel this order", MyOrder(id=order.id, act="cancel"))])
    elif not order.status.finished:
        text += ["", f"To change something, call {escape(shop.info.phone)}."]
    else:
        rows.append([button("Order this again", MyOrder(id=order.id, act="again"))])
    rows.append([button("My orders", Go(to="orders")), button("Home", HOME)])
    return "\n".join(text), keyboard(*rows)


def confirm_cancel(order: Order) -> Screen:
    return f"Cancel order #{order.id}?", keyboard(
        [
            button("Yes, cancel it", MyOrder(id=order.id, act="cancel_yes")),
            button("Keep it", MyOrder(id=order.id)),
        ]
    )


def status_notice(shop: Shop, order: Order) -> str:
    """The message a customer gets when their order moves on."""
    number = f"Order #{order.id}"
    due = "" if order.due_at is None else order_time_text(shop, order)
    if order.status is Status.ACCEPTED:
        when = f" It should be {'with you' if order.delivery else 'ready'} {due}." if due else ""
        return f"{number} is accepted.{when}"
    if order.status is Status.PREPARING:
        return f"We've started making order #{order.id}."
    if order.status is Status.READY:
        if order.delivery:
            return f"{number} is ready and leaves shortly."
        return f"{number} is ready to pick up at {escape(shop.info.address)}."
    if order.status is Status.ON_THE_WAY:
        return f"{number} is on the way. Please have {_total(shop, order)} ready."
    if order.status is Status.COMPLETED:
        return f"{number} is complete. Thank you, and enjoy your food!"
    reason = f" Reason: {escape(order.reason)}" if order.reason else ""
    verb = "couldn't take" if order.status is Status.REJECTED else "had to cancel"
    return f"Sorry, we {verb} order #{order.id}.{reason}"


def new_time_notice(shop: Shop, order: Order) -> str:
    what = "with you" if order.delivery else "ready"
    return f"The time for order #{order.id} has changed. It should be {what} " + (
        f"{order_time_text(shop, order)}."
    )


def _total(shop: Shop, order: Order) -> str:
    return shop.money.format(order.totals.total)
