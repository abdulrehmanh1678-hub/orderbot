"""What owners see."""

from __future__ import annotations

from datetime import date, timedelta
from html import escape

from orderbot.bot.callbacks import (
    Admin,
    EditCategory,
    EditGroup,
    EditHours,
    EditItem,
    ExpectAt,
    GiveReason,
    Go,
    MoveOrder,
    OwnerOrder,
    RemoveDayOff,
    ShowReport,
)
from orderbot.bot.customer_views import option_text
from orderbot.bot.outbox import Screen
from orderbot.bot.views import (
    STATUS_WORDS,
    Row,
    button,
    grid,
    keyboard,
    order_food_text,
    order_time_text,
    totals_text,
)
from orderbot.shop.choices import MAX_GROUPS, PICK_ANY, Group
from orderbot.shop.hours import DAY_NAMES, spans_text
from orderbot.shop.orders import Order, Status
from orderbot.shop.shop import Shop

REASONS = [
    "We're too busy right now.",
    "Something in it has sold out.",
    "The address is too far for us.",
    "We're about to close.",
]
READY_IN = [15, 20, 30, 45, 60, 90]
NEW_TIME_IN = [5, 10, 15, 20, 30, 45, 60, 90, 120]
_PANEL = [button("Owner's panel", Admin(to="home"))]


def panel(shop: Shop) -> Screen:
    waiting = shop.orders.open()
    new = sum(order.status is Status.PLACED for order in waiting)
    paused = shop.schedule.paused
    if paused:
        state = "Orders are paused. Customers can look but not order."
    elif shop.schedule.is_open():
        state = "Open and taking orders."
    else:
        state = "Closed now. Customers can order for later."
    counts = f"{len(waiting)} open orders, {new} waiting for an answer."
    return (
        f"<b>Owner's panel</b>\n\n{state}\n{counts}",
        keyboard(
            [button(f"Open orders ({len(waiting)})", Admin(to="orders"))],
            [
                button("Today's totals", ShowReport(day=shop.schedule.today().toordinal())),
                button("Edit the menu", Admin(to="menu")),
            ],
            [
                button("Opening hours", Admin(to="hours")),
                button("Resume orders", Admin(to="resume"))
                if paused
                else button("Pause orders", Admin(to="pause")),
            ],
            [button("Customer view", Go(to="home"))],
        ),
    )


# Orders


def open_orders(shop: Shop) -> Screen:
    waiting = shop.orders.open()
    if not waiting:
        return "There are no open orders.", keyboard(_PANEL)
    rows = []
    for order in waiting[:40]:
        when = "asap" if order.due_at is None else shop.schedule.time_text(order.due_at)
        label = f"#{order.id}  {STATUS_WORDS[order.status]}  {when}"
        rows.append([button(label, OwnerOrder(id=order.id))])
    text = f"<b>Open orders: {len(waiting)}</b>"
    if len(waiting) > 40:
        text += "\nThese are the first 40."
    return text, keyboard(*rows, _PANEL)


NEXT_LABEL = {
    Status.ACCEPTED: "Accept",
    Status.PREPARING: "Start preparing",
    Status.READY: "Mark as ready",
    Status.ON_THE_WAY: "Out for delivery",
}


def order_card(shop: Shop, order: Order, *, in_list: bool = False) -> Screen:
    """One order with the buttons for its next step.

    Each new order comes as a message of its own that stays about that order, so only a view
    opened from the list has a way back to the list.
    """
    customer = shop.customers.get(order.customer_id)
    who = f'<a href="tg://user?id={customer.id}">{escape(order.name)}</a>'
    if customer.username:
        who += f" (@{escape(customer.username)})"
    text = [
        f"<b>Order #{order.id}</b>: {STATUS_WORDS[order.status]}",
        "",
        order_food_text(shop, order),
        "",
        totals_text(shop, order.totals, delivery=order.delivery),
        "",
        f"<b>Delivery</b> to {escape(order.address or '')}" if order.delivery else "<b>Pickup</b>",
        f"When: {order_time_text(shop, order)}",
        f"Customer: {who}",
        f"Phone: {escape(order.phone)}",
    ]
    if order.note:
        text.append(f"Note: {escape(order.note)}")
    if order.reason:
        text.append(f"Reason: {escape(order.reason)}")
    text.append(f"Placed {shop.schedule.time_text(order.placed_at)}")
    rows: list[Row] = []
    target = order.next_status
    if target is Status.ACCEPTED and order.asap:
        rows.append([button("Accept", OwnerOrder(id=order.id, act="accept"))])
    elif target is Status.COMPLETED:
        rows.append([button("Paid and handed over", MoveOrder(id=order.id, to=target))])
    elif target is not None:
        rows.append([button(NEXT_LABEL[target], MoveOrder(id=order.id, to=target))])
    if order.status is Status.PLACED:
        rows[0].append(button("Turn down", OwnerOrder(id=order.id, act="rejected")))
    elif not order.status.finished:
        if order.status in {Status.ACCEPTED, Status.PREPARING}:
            rows.append([button("Change the time", OwnerOrder(id=order.id, act="time"))])
        rows.append([button("Cancel order", OwnerOrder(id=order.id, act="cancelled"))])
    if in_list:
        rows.append([button("Open orders", Admin(to="orders"))])
    return "\n".join(text), keyboard(*rows)


def ask_ready_time(order: Order) -> Screen:
    what = "with the customer" if order.delivery else "ready"
    choices = [
        button(f"{minutes} min", MoveOrder(id=order.id, to=Status.ACCEPTED, minutes=minutes))
        for minutes in READY_IN
    ]
    return f"When will order #{order.id} be {what}?", keyboard(
        *grid(choices, 3), [button("Back", OwnerOrder(id=order.id))]
    )


def ask_new_time(shop: Shop, order: Order) -> Screen:
    """The times are fixed when the question is asked, so a late tap still means the same."""
    now = shop.clock.timestamp()
    times = [now - now % 60 + minutes * 60 for minutes in NEW_TIME_IN]
    choices = [
        button(f"{shop.schedule.local(at):%H:%M}", ExpectAt(id=order.id, at=at)) for at in times
    ]
    what = "with the customer" if order.delivery else "ready"
    return (
        f"When will order #{order.id} be {what} now? The customer will get a message.",
        keyboard(*grid(choices, 3), [button("Back", OwnerOrder(id=order.id))]),
    )


def ask_reason(order: Order, target: Status) -> Screen:
    verb = "turning down" if target is Status.REJECTED else "cancelling"
    rows = [
        [button(reason, GiveReason(id=order.id, to=target, reason=number))]
        for number, reason in enumerate(REASONS)
    ]
    return (
        f"Why are you {verb} order #{order.id}? The customer will see the reason. "
        "Choose one, or type your own and send it.",
        keyboard(*rows, [button("Back", OwnerOrder(id=order.id))]),
    )


# The menu


def edit_menu(shop: Shop) -> Screen:
    rows = [
        [button(f"{c.name} ({len(shop.catalog.items(c.id))})", EditCategory(id=c.id))]
        for c in shop.catalog.categories()
    ]
    return "<b>Edit the menu</b>\n\nChoose a section.", keyboard(
        *rows, [button("New section", Admin(to="new_category"))], _PANEL
    )


def edit_category(shop: Shop, category_id: int) -> Screen:
    section = shop.catalog.category(category_id)
    rows = []
    for item in shop.catalog.items(category_id):
        state = shop.money.format(item.price)
        if not item.available:
            state += ", sold out"
        elif item.stock is not None:
            state += f", {item.stock} left"
        rows.append([button(f"{item.name}  {state}", EditItem(id=item.id))])
    return f"<b>{escape(section.name)}</b>\n\nChoose an item to change it.", keyboard(
        *rows,
        [button("New item", EditCategory(id=category_id, act="add"))],
        [
            button("Rename section", EditCategory(id=category_id, act="rename")),
            button("Remove section", EditCategory(id=category_id, act="remove")),
        ],
        [button("Back", Admin(to="menu"))],
    )


def edit_item(shop: Shop, item_id: int) -> Screen:
    item = shop.catalog.live_item(item_id)
    stock = "no limit" if item.stock is None else f"{item.stock} left"
    text = [
        f"<b>{escape(item.name)}</b>",
        escape(item.description) or "No description.",
        "",
        f"Price: {shop.money.format(item.price)}",
        f"Portions: {stock}",
        f"On the menu: {'yes' if item.available else 'marked as sold out'}",
    ]
    text += [
        f"{escape(group.name)}: {escape(', '.join(option.name for option in group.options))}"
        for group in shop.choices.groups(item_id)
    ]

    def act(label: str, name: str) -> Row:
        return [button(label, EditItem(id=item_id, act=name))]

    toggle = (
        act("Mark as sold out", "sold_out") if item.available else act("Back on the menu", "back")
    )
    return "\n".join(text), keyboard(
        toggle,
        act("Price", "price") + act("Portions left", "stock"),
        act("Name", "name") + act("Description", "description"),
        act("Sizes and extras", "choices"),
        act("Remove from the menu", "remove"),
        [button("Back", EditCategory(id=item.category_id))],
    )


def edit_choices(shop: Shop, item_id: int) -> Screen:
    item = shop.catalog.live_item(item_id)
    groups = shop.choices.groups(item_id)
    rows = [[button(group.name, EditGroup(id=group.id))] for group in groups]
    if len(groups) < MAX_GROUPS:
        rows += [
            [button("Add a choice, like the size", EditItem(id=item_id, act="add_choice"))],
            [button("Add extras", EditItem(id=item_id, act="add_extras"))]
            if not any(group.pick == PICK_ANY for group in groups)
            else [],
        ]
    return (
        f"<b>{escape(item.name)}</b>\n\n"
        "Customers pick one answer for a choice, like the size, and any number of extras.",
        keyboard(*rows, [button("Back", EditItem(id=item_id))]),
    )


def edit_group(shop: Shop, group: Group) -> Screen:
    item = shop.catalog.live_item(group.item_id)
    text = [f"<b>{escape(item.name)}: {escape(group.name)}</b>", ""]
    text += [escape(option_text(shop, option.name, option.price)) for option in group.options]
    return "\n".join(text), keyboard(
        [
            button("Change", EditGroup(id=group.id, act="change")),
            button("Remove", EditGroup(id=group.id, act="remove")),
        ],
        [button("Back", EditItem(id=item.id, act="choices"))],
    )


OPTIONS_QUESTION = (
    "Send one on each line. Put a plus and a price after those that cost more, like this:\n\n"
    "<code>Regular\nLarge +2.50</code>"
)


def ask_options(shop: Shop, name: str, now: Group | None = None) -> str:
    text = f"What can people pick for {escape(name)}? {OPTIONS_QUESTION}"
    if now is not None:
        lines = [
            f"{option.name} +{shop.money.plain(option.price)}" if option.price else option.name
            for option in now.options
        ]
        text += f"\n\nIt is this now:\n\n<code>{escape(chr(10).join(lines))}</code>"
    return text


def confirm_remove_item(shop: Shop, item_id: int) -> Screen:
    item = shop.catalog.live_item(item_id)
    return f"Remove {escape(item.name)} from the menu for good?", keyboard(
        [
            button("Yes, remove it", EditItem(id=item_id, act="remove_yes")),
            button("Keep it", EditItem(id=item_id)),
        ]
    )


# Hours


def hours(shop: Shop) -> Screen:
    week = shop.schedule.week()
    text = ["<b>Opening hours</b>", ""]
    text += [f"{name}: {spans_text(week[day])}" for day, name in enumerate(DAY_NAMES)]
    rows = grid([button(name, EditHours(weekday=day)) for day, name in enumerate(DAY_NAMES)], 2)
    days_off = shop.schedule.days_off()
    if days_off:
        text += ["", "Days off: " + ", ".join(_long_day(day) for day in days_off)]
        rows += [
            [button(f"Open on {_long_day(day)} after all", RemoveDayOff(day=day.toordinal()))]
            for day in days_off[:10]
        ]
    text += ["", "Choose a day to change it."]
    rows.append([button("Add a day off", Admin(to="day_off"))])
    return "\n".join(text), keyboard(*rows, _PANEL)


def _long_day(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b} {day.year}"


# Totals


def report(shop: Shop, day_number: int) -> Screen:
    today = shop.schedule.today()
    day = min(date.fromordinal(day_number), today)
    totals = shop.reports.day(day)
    money = shop.money.format
    title = "Today" if day == today else _long_day(day)
    text = [f"<b>{title}</b>", ""]
    if totals.completed:
        text += [
            f"Completed orders: {totals.completed} "
            f"({totals.pickup} pickup, {totals.delivery} delivery)",
            f"Food: {money(totals.subtotal)}",
        ]
        if totals.delivery_fees:
            text.append(f"Delivery fees: {money(totals.delivery_fees)}")
        if totals.tax:
            text.append(f"Tax: {money(totals.tax)}")
        text.append(f"<b>Total taken: {money(totals.total)}</b>")
        average = (totals.total + totals.completed // 2) // totals.completed
        text += [f"Average order: {money(average)}", "", "Best sellers:"]
        text += [f"{sold} × {escape(name)}" for name, sold in totals.best_sellers]
    else:
        text.append("No completed orders.")
    if totals.turned_down:
        text += ["", f"Turned down or cancelled: {totals.turned_down}"]
    if day == today and totals.still_open:
        text += ["", f"Still open: {totals.still_open}"]
    earlier = ShowReport(day=(day - timedelta(days=1)).toordinal())
    moves = [button("Day before", earlier)]
    if day < today:
        moves.append(button("Day after", ShowReport(day=(day + timedelta(days=1)).toordinal())))
    return "\n".join(text), keyboard(moves, _PANEL)
