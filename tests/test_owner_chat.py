"""Whole conversations of owners."""

from __future__ import annotations

import logging

from orderbot.shop.orders import Status
from tests.world import FRIDAY_NOON, World


async def test_two_owners_answer_the_same_order(make_world):
    world: World = await make_world(owners=2)
    first, second, sam = *world.owners, world.sam
    await sam.order_pickup()
    assert "waiting for an answer" in first.screen
    assert "waiting for an answer" in second.screen
    await first.tap("Accept")
    message, data = second.find("Turn down")
    world.telegram.press(second.person, message, data)
    await first.tap("20 min")
    # Both cards now show the truth, whoever pressed what.
    assert "Order #1: accepted" in first.screen
    assert "Order #1: accepted" in second.screen
    await second.press_data("why:1:rejected:0")
    assert "so that can't be done any more" in second.toast
    assert world.app.shop.orders.get(1).status is Status.ACCEPTED
    assert sum("accepted" in text for text in sam.texts) == 1


async def test_pressing_accept_twice_tells_the_customer_once(world: World):
    await world.sam.order_pickup()
    await world.owner.tap("Accept")
    await world.owner.tap_quickly("30 min", times=4)
    assert world.owner.toast == "Order #1 is already accepted."
    assert sum("is accepted" in text for text in world.sam.texts) == 1


async def test_turning_down_with_a_typed_reason(world: World):
    await world.sam.order_pickup()
    await world.owner.tap("Turn down")
    await world.owner.say("Our oven is <broken>")
    assert "Reason: Our oven is <broken>" in world.sam.screen
    assert world.owner.screen == "Order #1: turned down."
    assert any("Reason: Our oven is <broken>" in text for text in world.owner.texts)


async def test_cancelling_after_accepting(world: World):
    await world.sam.order_pickup()
    await world.owner.tap("Accept", "15 min", "Start preparing", "Cancel order")
    await world.owner.tap("Something in it has sold out.")
    assert "Sorry, we had to cancel order #1." in world.sam.screen
    assert "Order #1: cancelled" in world.owner.screen


async def test_the_list_of_open_orders(world: World):
    owner = world.owner
    await owner.say("/open")
    assert owner.screen == "There are no open orders."
    await world.sam.order_pickup()
    await world.noor.order_pickup()
    await owner.say("/open")
    assert "Open orders: 2" in owner.screen
    await owner.tap("#2")
    assert "Noor <b>&" in owner.screen
    await owner.tap("Accept", "45 min")
    # The same order also has a card of its own, which follows along.
    assert sum("Order #2: accepted" in text for text in owner.texts) == 2
    await owner.tap("Open orders")
    assert any(label.startswith("#2  accepted") for label in owner.labels)


async def test_an_owner_who_starts_late_gets_the_waiting_orders(make_world, caplog):
    world: World = await make_world(start=False)
    await world.start_bot()
    with caplog.at_level(logging.WARNING):
        await world.sam.order_pickup()
    assert "never started it" in caplog.text
    assert world.owner.bot_messages == []
    await world.owner.say("/start")
    assert "Order #1: waiting for an answer" in world.owner.screen
    assert "today" in [command["command"] for command in world.owner.person.commands]


async def test_editing_the_menu(world: World):
    owner, sam = world.owner, world.sam
    await owner.say("/admin")
    await owner.tap("Edit the menu", "New section")
    await owner.say("bowls")
    assert "already a section called bowls" in owner.screen
    await owner.say("Soups")
    await owner.tap("New item")
    await owner.say("Tomato & basil soup")
    await owner.say("cheap")
    assert "doesn't look like a price" in owner.screen
    await owner.say("6,5")
    assert "Price: $6.50" in owner.screen
    await owner.tap("Description")
    await owner.say("With <croutons>")
    await owner.tap("Name")
    await owner.say("Roast tomato soup")
    await owner.tap("Portions left")
    await owner.say("lots")
    assert "Send how many portions are left" in owner.screen
    await owner.say("3")
    await sam.say("/menu")
    await sam.tap("Soups", "Roast tomato soup")
    assert "With <croutons>" in sam.screen
    assert "Only 3 left." in sam.screen

    await owner.tap("Mark as sold out")
    await sam.tap("Add to cart")
    assert sam.toast == "Roast tomato soup is sold out."
    assert "Sold out for now." in sam.screen
    await owner.tap("Back on the menu", "Remove from the menu", "Yes, remove it")
    await sam.say("/menu")
    assert "Soups" not in sam.labels
    await owner.tap("Rename section")
    await owner.say("Broths")
    await owner.tap("Remove section")
    assert "Broths is gone." in owner.toast


async def test_a_section_with_items_is_not_removed(world: World):
    await world.owner.say("/admin")
    await world.owner.tap("Edit the menu", "Bowls", "Remove section")
    assert "Remove its items first" in world.owner.toast


async def test_changing_hours_and_days_off(world: World):
    owner, sam = world.owner, world.sam
    await owner.say("/admin")
    await owner.tap("Opening hours", "Friday")
    assert "It's 11:00-22:00 now." in owner.screen
    await owner.say("whenever")
    assert "couldn't read those hours" in owner.screen
    await owner.say("17-2")
    assert "Friday: 17:00-02:00" in owner.screen
    await sam.say("/start")
    assert "open today at 17:00" in sam.screen

    await owner.tap("Add a day off")
    await owner.say("tomorrow")
    assert "year-month-day" in owner.screen
    await owner.say("2026-06-13")
    assert "Days off: Sat 13 Jun 2026" in owner.screen
    await sam.say("/info")
    assert "Closed on tomorrow" in sam.screen
    await owner.tap("Open on Sat 13 Jun 2026 after all")
    assert "Days off" not in owner.screen


async def test_totals_of_the_day(world: World):
    owner = world.owner
    await owner.say("/today")
    assert "No completed orders." in owner.screen
    for customer in (world.sam, world.noor):
        await customer.order_pickup()
        await owner.tap("Accept", "15 min", "Start preparing", "Mark as ready")
        await owner.tap("Paid and handed over")
    await world.sam.order_pickup()
    await owner.tap("Turn down", "We're about to close.")
    await world.sam.order_pickup()
    await owner.say("/today")
    assert "Completed orders: 2 (2 pickup, 0 delivery)" in owner.screen
    assert "Total taken: $49.68" in owner.screen
    assert "Average order: $24.84" in owner.screen
    assert "4 × Smoky lentil bowl" in owner.screen
    assert "Turned down or cancelled: 1" in owner.screen
    assert "Still open: 1" in owner.screen
    await owner.tap("Day before")
    assert "Thu 11 Jun 2026" in owner.screen
    assert "No completed orders." in owner.screen
    await owner.tap("Day after")
    assert "Today" in owner.screen


async def test_a_forgotten_order_is_brought_up_once(world: World):
    await world.sam.order_pickup()
    world.app.do_chores()
    await world.settle()
    assert "still waiting" not in world.owner.screen
    world.clock.advance(minutes=6)
    world.app.do_chores()
    world.app.do_chores()
    await world.settle()
    reminders = [text for text in world.owner.texts if "still waiting" in text]
    assert reminders == ["Order #1 is still waiting for an answer."]
    await world.owner.tap("Open it", "Accept", "15 min")
    assert "is accepted" in world.sam.screen


def answers(world: World, words: str) -> list[str]:
    return [text for text in world.owner.texts if words in text]


async def look(world: World, **later: float) -> None:
    world.clock.advance(**later)
    world.app.do_chores()
    await world.settle()


async def test_reminders_come_less_and_less_often(world: World):
    await world.sam.order_pickup()
    minutes = []
    for minute in range(1, 59):
        before = len(answers(world, "still waiting"))
        await look(world, minutes=1)
        if len(answers(world, "still waiting")) > before:
            minutes.append(minute)
    assert minutes == [5, 10, 20, 40]


async def test_nobody_is_woken_for_an_order_for_tomorrow(world: World):
    world.clock.set(FRIDAY_NOON.replace(hour=23))
    await world.sam.fill_cart()
    await world.sam.tap("Cart", "Check out", "Pickup", "Tomorrow", "18:00")
    await world.sam.say("+1 555 0142")
    await world.sam.tap("Place order")
    await look(world, hours=3)
    assert answers(world, "still waiting") == []
    await look(world, hours=9, minutes=5)  # Just after opening on Saturday
    assert len(answers(world, "still waiting")) == 1
    assert world.app.shop.orders.get(1).status is Status.PLACED
    await look(world, hours=7)
    assert world.app.shop.orders.get(1).status is Status.REJECTED


async def test_an_order_nobody_answers_is_turned_down(world: World):
    sam = world.sam
    await sam.say("/menu")
    await sam.tap("Bowls", "Slow lamb shank", "Add to cart", "Cart", "Check out", "Pickup")
    await sam.tap("As soon as possible")
    await sam.say("+1 555 0142")
    await sam.tap("Place order")
    assert world.app.shop.catalog.item(4).stock == 7
    await look(world, minutes=59)
    assert world.app.shop.orders.get(1).status is Status.PLACED
    await look(world, minutes=2)
    await look(world, minutes=2)
    assert sam.screen == "Sorry, we couldn't take order #1. Reason: Nobody could answer it in time."
    assert len(answers(world, "Nobody answered order #1 in time")) == 1
    assert len(answers(world, "Order #1: turned down")) == 1
    assert world.app.shop.catalog.item(4).stock == 8
    await world.owner.press_data("move:1:accepted:15")
    assert "so that can't be done any more" in world.owner.toast


async def test_orders_can_wait_for_ever(make_world):
    world: World = await make_world(give_up_after_minutes=0, remind_after_minutes=0)
    await world.sam.order_pickup()
    await look(world, days=2)
    assert world.app.shop.orders.get(1).status is Status.PLACED
    assert answers(world, "still waiting") == []


async def test_a_kitchen_that_runs_late_tells_the_customer(world: World):
    owner, sam = world.owner, world.sam
    await sam.order_pickup()
    await owner.tap("Accept", "15 min", "Change the time")
    assert owner.labels[:3] == ["12:05", "12:10", "12:15"]
    world.clock.advance(minutes=3)
    await owner.tap_quickly("12:45", times=3)
    late = "The time for order #1 has changed. It should be ready today at about 12:45."
    assert [text for text in sam.texts if "has changed" in text] == [late]
    assert "When: today at about 12:45" in owner.screen
    assert owner.toast == "Order #1 already has that time."
    await sam.tap("See the order")
    assert "When: today at about 12:45" in sam.screen

    await owner.tap("Change the time")
    old = owner.find("12:")
    await owner.tap("Back")
    world.clock.advance(minutes=30)
    await owner.press_data(old[1])
    assert owner.toast == "That time has passed. Please pick another."
    await owner.tap("Start preparing", "Mark as ready")
    assert "Change the time" not in owner.labels
    await owner.press_data(f"late:1:{world.clock.timestamp() + 600}")
    assert owner.toast == "Order #1 is ready now."


async def test_old_buttons_change_nothing(world: World):
    owner = world.owner
    await world.sam.order_pickup()
    await owner.tap("Accept", "15 min", "Start preparing", "Mark as ready", "Paid and handed over")
    for data in ("move:1:accepted:15", "move:1:placed:0", "why:1:cancelled:1", "ord:1:accept"):
        await owner.press_data(data)
        assert world.app.shop.orders.get(1).status is Status.COMPLETED
    assert "Order #1: completed" in owner.screen


async def test_panel_describes_the_shop(world: World):
    owner = world.owner
    await owner.tap("Owner's panel")
    assert "Open and taking orders." in owner.screen
    assert "0 open orders" in owner.screen
    world.clock.set(FRIDAY_NOON.replace(hour=23))
    await owner.say("/admin")
    assert "Closed now." in owner.screen
    await owner.tap("Customer view")
    assert "See the menu" in owner.labels


async def test_an_owner_can_leave_a_question(world: World):
    owner = world.owner
    await owner.say("/admin")
    await owner.tap("Edit the menu", "Bowls", "Smoky lentil bowl", "Price")
    dice = {"emoji": "🎲", "value": 3}
    world.telegram.write(owner.person, "[dice]", dice=dice)
    await world.settle()
    assert "Please type your answer as text" in owner.screen
    await owner.say("/cancel")
    await owner.say("1.00")
    assert world.app.shop.catalog.item(1).price == 950
