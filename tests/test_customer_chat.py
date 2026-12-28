"""Whole conversations of customers, through the real bot and over HTTP."""

from __future__ import annotations

import logging

import pytest

from orderbot.shop.orders import Status
from tests.world import FRIDAY_NOON, World


def order(world: World, number: int = 1):
    return world.app.shop.orders.get(number)


async def test_pickup_from_hello_to_goodbye(world: World):
    sam, owner = world.sam, world.owner
    await sam.say("/start")
    assert "Copper Ladle Kitchen" in sam.screen
    assert "We're open now." in sam.screen
    await sam.fill_cart()
    assert "Cart: 3 for $22.95" in sam.labels
    await sam.tap("Cart")
    assert "2 × Smoky lentil bowl  $19.00" in sam.screen
    await sam.tap("Check out", "Pickup", "As soon as possible")
    assert any("Which phone number" in text for text in sam.texts)
    await sam.say("+1 555 0142")
    assert "Food: $22.95" in sam.screen
    assert "Tax: $1.89" in sam.screen
    assert "Total: $24.84" in sam.screen
    assert "Pickup at 12 Example Street, Sampletown" in sam.screen
    assert "You pay when you pick up." in sam.screen
    await sam.tap("Place order for $24.84")
    assert "Order #1 for $24.84 is with the kitchen" in sam.screen

    assert "Order #1: waiting for an answer" in owner.screen
    assert "Phone: +1 555 0142" in owner.screen
    await owner.tap("Accept", "30 min")
    assert sam.screen == "Order #1 is accepted. It should be ready today at about 12:30."
    await owner.tap("Start preparing")
    assert sam.screen == "We've started making order #1."
    await owner.tap("Mark as ready")
    assert "ready to pick up at 12 Example Street" in sam.screen
    await owner.tap("Paid and handed over")
    assert "complete" in sam.screen
    assert order(world).status is Status.COMPLETED
    assert "Order #1: completed" in owner.screen
    # The whole order lived in one message on the owner's side.
    assert sum("Order #1" in text for text in owner.texts) == 1


async def test_delivery_at_a_chosen_time_with_a_note(world: World):
    sam, owner = world.sam, world.owner
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Delivery")
    assert "Where should we deliver?" in sam.screen
    await sam.say("5 Sample Road\nFlat 2")
    await sam.tap("Tomorrow")
    assert sam.labels[0] == "11:30"
    await sam.tap("18:00")
    await sam.share_contact()
    assert "Delivery to 5 Sample Road, Flat 2" in sam.screen
    assert "When: tomorrow at 18:00" in sam.screen
    assert "Delivery: $3.50" in sam.screen
    assert "Total: $28.34" in sam.screen
    await sam.tap("Add a note")
    await sam.say("Ring <twice> & wait")
    assert "Note: Ring <twice> & wait" in sam.screen
    await sam.tap("Place order")
    assert "Note: Ring <twice> & wait" in owner.screen
    assert "When: tomorrow at 18:00" in owner.screen
    await owner.tap("Accept")
    assert sam.screen == "Order #1 is accepted. It should be with you tomorrow at 18:00."
    await owner.tap("Start preparing", "Mark as ready", "Out for delivery")
    assert "Please have $28.34 ready." in sam.screen
    await owner.tap("Paid and handed over")
    assert order(world).status is Status.COMPLETED


async def test_pressing_confirm_many_times_places_one_order(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "As soon as possible")
    await sam.say("555 0142 00")
    await sam.tap_quickly("Place order", times=5)
    assert world.app.db.value("SELECT count(*) FROM orders") == 1
    assert "This is already order #1." in sam.toast
    assert sum("Order #1" in text for text in world.owner.texts) == 1


async def test_pressing_plus_twice_on_the_same_screen_adds_one(world: World):
    """The button says "make it 2", so an accidental double tap can't make it 3."""
    sam = world.sam
    await sam.say("/menu")
    await sam.tap("Bowls", "Smoky lentil bowl", "Add to cart")
    await sam.tap_quickly("+", times=3)
    assert "In your cart: 2 for $19.00" in sam.screen
    await sam.tap("+")
    assert "In your cart: 3 for $28.50" in sam.screen


async def test_the_same_update_delivered_twice_counts_once(world: World, caplog):
    """Telegram sends an update again when the bot stops before it has confirmed it."""
    world.telegram.write(world.sam.person, "/id")
    repeated = dict(world.telegram.updates[-1])
    await world.settle()
    await world.stop_bot()
    world.telegram.updates.append(repeated)
    with caplog.at_level(logging.INFO):
        await world.start_bot()
        await world.settle()
    assert "was already handled" in caplog.text
    assert world.sam.texts == ["Your Telegram id is 2001."]


async def test_a_price_change_is_shown_before_it_is_charged(world: World):
    sam, owner = world.sam, world.owner
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "As soon as possible")
    await sam.say("+1 555 0142")
    await owner.say("/admin")
    await owner.tap("Edit the menu", "Bowls", "Smoky lentil bowl", "Price")
    await owner.say("10")
    await sam.tap("Place order for $24.84")
    assert "Something in this order has changed" in sam.toast
    assert "Total: $25.93" in sam.screen
    assert world.app.db.value("SELECT count(*) FROM orders") == 0
    await sam.tap("Place order for $25.93")
    assert order(world).totals.total == 2593


async def test_two_customers_want_the_last_portion(world: World):
    sam, noor, owner = world.sam, world.noor, world.owner
    await owner.say("/admin")
    await owner.tap("Edit the menu", "Bowls", "Slow lamb shank", "Portions left")
    await owner.say("1")
    for customer in (sam, noor):
        await customer.say("/menu")
        await customer.tap("Bowls", "Slow lamb shank")
        assert "Only 1 left." in customer.screen
        await customer.tap("Add to cart")
        assert "+" not in customer.labels
        await customer.tap("Cart", "Check out", "Pickup", "As soon as possible")
        await customer.say("+1 555 0142")
    await sam.tap("Place order")
    await noor.tap("Place order")
    assert "Slow lamb shank: sold out" in noor.toast
    assert "sold out" in noor.screen
    assert "Check out" not in noor.labels
    assert world.app.db.value("SELECT count(*) FROM orders") == 1

    # Turning Sam down puts the portion back, so Noor can have it.
    await owner.tap("Turn down", "We're too busy right now.")
    assert "Sorry, we couldn't take order #1. Reason: We're too busy right now." in sam.screen
    await noor.say("/cart")
    await noor.tap("Check out", "Place order")
    assert order(world, 2).customer_id == noor.id


async def test_delivery_minimum_and_free_delivery(world: World):
    sam = world.sam
    await sam.say("/menu")
    await sam.tap("Bowls", "Smoky lentil bowl", "Add to cart", "Cart", "Check out")
    assert "It starts at $15.00 of food" in sam.screen
    await sam.tap("Delivery")
    assert "Add $5.50 more, or choose pickup" in sam.toast
    for _ in range(4):
        await sam.say("/cart")
        await sam.tap("+")
    await sam.tap("Check out", "Delivery")
    await sam.say("5 Sample Road")
    await sam.tap("As soon as possible")
    await sam.say("+1 555 0142")
    assert "Delivery: free" in sam.screen


async def test_customer_cancels_before_and_after_the_kitchen_answers(world: World):
    sam, owner = world.sam, world.owner
    await sam.order_pickup()
    await sam.tap("See the order", "Cancel this order", "Yes, cancel it")
    assert "Order #1: cancelled" in sam.screen
    assert owner.screen == "The customer cancelled order #1."
    assert "Order #1: cancelled" in owner.texts[-2]

    await sam.order_pickup()
    await sam.tap("See the order", "Cancel this order")
    await owner.tap("Accept", "15 min")
    await sam.tap("Yes, cancel it")
    assert "The kitchen has already answered. Please call +1 555 0100." in sam.toast
    assert order(world, 2).status is Status.ACCEPTED


async def test_order_again_uses_todays_menu(world: World):
    sam, owner = world.sam, world.owner
    await sam.order_pickup()
    await owner.tap("Accept", "15 min", "Start preparing", "Mark as ready", "Paid and handed over")
    await owner.say("/admin")
    await owner.tap("Edit the menu", "Flatbreads", "Garlic flatbread", "Mark as sold out")
    await sam.say("/orders")
    await sam.tap("#1", "Order this again")
    assert "Not all of this is available now: Garlic flatbread." in sam.toast
    assert "2 × Smoky lentil bowl" in sam.screen
    assert "Garlic" not in sam.screen


async def test_saved_details_are_offered_and_can_be_forgotten(world: World):
    sam = world.sam
    await sam.order_pickup()
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "As soon as possible")
    assert "Last time you used: +1 555 0142" in sam.screen
    await sam.tap("Use +1 555 0142")
    assert "Phone: +1 555 0142" in sam.screen
    await sam.say("/info")
    await sam.tap("Forget my phone and address")
    assert world.app.shop.customers.get(sam.id).phone is None
    assert "Forget my phone and address" not in sam.labels


async def test_wrong_answers_are_explained_and_the_question_stays(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "As soon as possible")
    await sam.say("call me maybe")
    assert "doesn't look like a phone number" in sam.screen
    await sam.share_contact(of=999)
    assert "somebody else's contact" in sam.screen
    world.telegram.write(sam.person, "[photo]", photo=[])
    await world.settle()
    assert "Please type your answer as text" in sam.screen
    await sam.say("+1 555 0142")
    assert "Please check your order" in sam.screen


async def test_everything_on_the_review_can_be_changed(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Delivery")
    await sam.say("5 Sample Road")
    await sam.tap("As soon as possible")
    await sam.say("+1 555 0142")
    await sam.tap("Change address")
    await sam.say("6 Sample Road")
    assert "Delivery to 6 Sample Road" in sam.screen
    await sam.tap("Change time", "Today", "Another day", "Today", "19:00")
    assert "When: today at 19:00" in sam.screen
    await sam.tap("Change phone")
    await sam.say("+1 555 0143")
    await sam.tap("Pick up instead")
    assert "Pickup at" in sam.screen
    assert "Delivery:" not in sam.screen
    await sam.tap("Deliver instead")
    assert "Delivery to 6 Sample Road" in sam.screen
    await sam.tap("Add a note", "No note")
    assert "Note:" not in sam.screen


async def test_a_time_that_has_passed_is_asked_again(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup", "Today", "13:00")
    await sam.say("+1 555 0142")
    world.clock.set(FRIDAY_NOON.replace(hour=12, minute=36))
    await sam.tap("Add a note")
    await sam.say("No onions")
    assert "When: today at 13:00" in sam.screen, "a few minutes late is still fine"
    world.clock.set(FRIDAY_NOON.replace(hour=12, minute=45))
    await sam.tap("Place order")
    assert "Something in this order has changed" in sam.toast
    assert "When should we have it ready?" in sam.screen
    await sam.tap("Today", "13:30", "Place order")
    assert order(world).note == "No onions"


async def test_ordering_while_closed_is_for_later_only(world: World):
    world.clock.set(FRIDAY_NOON.replace(hour=23))
    sam = world.sam
    await sam.say("/start")
    assert "We're closed now and open tomorrow at 11:00." in sam.screen
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Pickup")
    assert not any("As soon as possible" in label for label in sam.labels)
    assert "Tomorrow" in sam.labels
    assert "Today" not in sam.labels


async def test_paused_shop_takes_no_orders(world: World):
    sam, owner = world.sam, world.owner
    await sam.fill_cart()
    await owner.say("/admin")
    await owner.tap("Pause orders")
    await sam.tap("Cart", "Check out")
    assert "isn't taking orders right now" in sam.toast
    await owner.tap("Resume orders")
    await sam.tap("Check out")
    assert "Pickup or delivery?" in sam.screen


async def test_too_many_unanswered_orders(world: World):
    for _ in range(3):
        await world.sam.order_pickup()
    await world.sam.fill_cart()
    await world.sam.tap("Cart", "Check out")
    assert "3 orders waiting for an answer" in world.sam.toast


async def test_an_empty_cart_and_no_orders(world: World):
    sam = world.sam
    await sam.say("/cart")
    assert sam.screen == "Your cart is empty."
    await sam.say("/orders")
    assert sam.screen == "You haven't ordered yet."
    await sam.fill_cart()
    await sam.tap("Cart", "Empty the cart")
    assert sam.screen == "Your cart is empty."
    await sam.press_data("go:checkout")
    assert "Your cart is empty." in sam.toast


async def test_cart_lines_can_be_changed_and_removed(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart")
    await sam.tap("−", "−")
    assert "lentil" not in sam.screen
    assert "Garlic flatbread" in sam.screen


@pytest.mark.parametrize("text", ["hello?", "/nonsense", "5 bowls please"])
async def test_other_messages_get_the_buttons(world: World, text: str):
    await world.sam.say(text)
    assert "See the menu" in world.sam.labels


async def test_a_command_in_the_middle_of_a_question_is_a_command(world: World):
    sam = world.sam
    await sam.fill_cart()
    await sam.tap("Cart", "Check out", "Delivery")
    await sam.say("/menu")
    assert sam.screen == "What would you like?"
    await sam.say("5 Sample Road")
    assert world.app.shop.customers.get(sam.id).address is None


async def test_groups_are_ignored(world: World):
    group = {"id": -100, "type": "supergroup", "title": "Lunch"}
    message = {"message_id": 1, "date": 1, "chat": group, "text": "/start"}
    message["from"] = world.sam.person.user_json()
    world.telegram.push({"message": message})
    await world.settle()
    assert world.sam.bot_messages == []
