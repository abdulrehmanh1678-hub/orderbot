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
