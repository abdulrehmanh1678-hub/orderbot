"""Sizes, extras and other choices, from the menu to the kitchen."""

from __future__ import annotations

import io
import sqlite3

import pytest

from orderbot.config import Business
from orderbot.db import MIGRATIONS, Database
from orderbot.errors import ShopError
from orderbot.money import Currency
from orderbot.shop.carts import MAX_NAMES
from orderbot.shop.choices import PICK_ANY, PICK_ONE, parse_options
from orderbot.shop.orders import Status
from orderbot.shop.shop import Shop
from tests.test_shop import SAM, complete, place
from tests.world import CONFIG, TestClock, World, business, make_shop

# The sample menu: Regular 1, Large 2, Mild 3, Hot 4, Extra chicken 5, Avocado 6, Flatbread 7.
CHICKEN = 3
LAMB = 4


async def test_a_customer_picks_a_size_and_extras(world: World):
    sam, owner = world.sam, world.owner
    await sam.say("/menu")
    await sam.tap("Bowls")
    assert "Lemon chicken bowl  from $11.25" in sam.labels
    await sam.tap("Lemon chicken bowl")
    assert "Size: Regular\nHeat: Mild\nExtras: none" in sam.screen
    assert sam.labels[:4] == ["✓ Regular", "Large  +$2.50", "✓ Mild", "Hot"]
    await sam.tap("Large", "Hot", "Avocado", "Extra chicken")
    assert "Size: Large\nHeat: Hot\nExtras: Extra chicken, Avocado" in sam.screen
    await sam.tap("✓ Avocado", "Add to cart for $16.75", "+")
    assert "In your cart: 2 for $33.50" in sam.screen
    await sam.tap("✓ Extra chicken")
    assert "In your cart" not in sam.screen, "without the extra it is another line"
    await sam.tap("Add to cart for $13.75", "Cart")
    assert "2 × Lemon chicken bowl (Large, Hot, Extra chicken)  $33.50" in sam.screen
    assert "1 × Lemon chicken bowl (Large, Hot)  $13.75" in sam.screen
    await sam.tap("Check out", "Pickup", "As soon as possible")
    await sam.say("+1 555 0142")
    assert "Food: $47.25" in sam.screen
    await sam.tap("Place order")
    assert "2 × Lemon chicken bowl (Large, Hot, Extra chicken)  $33.50" in owner.screen

    await owner.tap("Turn down", "We're too busy")
    await sam.tap("See the order", "Order this again")
    assert "2 × Lemon chicken bowl (Large, Hot, Extra chicken)  $33.50" in sam.screen
    assert "1 × Lemon chicken bowl (Large, Hot)  $13.75" in sam.screen


async def test_tapping_an_option_twice_changes_nothing(world: World):
    await world.sam.say("/menu")
    await world.sam.tap("Bowls", "Lemon chicken bowl")
    await world.sam.tap_quickly("Avocado", times=4)
    assert "Extras: Avocado" in world.sam.screen
    await world.sam.tap_quickly("Large", times=3)
    assert "Size: Large" in world.sam.screen


async def test_an_owner_adds_a_size_and_extras(world: World):
    owner, sam = world.owner, world.sam
    await owner.say("/admin")
    await owner.tap("Edit the menu", "Drinks", "Mint lemonade", "Sizes and extras")
    await owner.tap("Add a choice, like the size")
    assert "What is there to choose for Mint lemonade?" in owner.screen
    await owner.say("Size")
    await owner.say("Glass")
    assert "Send at least two" in owner.screen
    await owner.say("Glass\nJug + $4.5\n")
    assert "Mint lemonade: Size\n\nGlass\nJug  +$4.50" in owner.screen
    await owner.tap("Change")
    assert "It is this now:\n\nGlass\nJug +4.50" in owner.screen
    await owner.say("Glass\nJug +5\nBarrel <big> +40")
    assert "Barrel <big>  +$40.00" in owner.screen
    await owner.tap("Back", "Add extras")
    await owner.say("Ice\nIce")
    assert "Ice is there twice." in owner.screen
    await owner.say("Ice")
    await owner.tap("Back")
    assert not any(label.startswith("Add extras") for label in owner.labels)
    await owner.tap("Back")
    assert "Size: Glass, Jug, Barrel <big>\nExtras: Ice" in owner.screen

    await sam.say("/menu")
    await sam.tap("Drinks", "Mint lemonade  from $3.25", "Jug", "Add to cart for $8.25")
    await owner.tap("Sizes and extras", "Size", "Remove")
    assert owner.toast == "Size is gone."
    await sam.tap("Cart")
    assert "This one is no longer offered like this." in sam.screen
    assert "Check out" not in sam.labels
    await sam.tap("−")
    assert sam.screen == "Your cart is empty."


def test_an_option_that_keeps_its_name_stays_in_the_cart(shop: Shop):
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, CHICKEN, 1, "2.4.6")
    size, heat, extras = shop.choices.groups(CHICKEN)
    shop.choices.set_options(size.id, [("Huge", 500), ("large", 300), ("Regular", 0)])
    line = shop.carts.get(SAM).lines[0]
    assert (line.name, line.price, line.problem) == (
        "Lemon chicken bowl (large, Hot, Avocado)",
        1125 + 300 + 150,
        None,
    )
    shop.choices.set_options(extras.id, [("Flatbread", 200)])
    assert shop.carts.get(SAM).lines[0].problem == "no longer offered like this"
    with pytest.raises(ShopError, match="Please change your cart first"):
        shop.checkout.begin(SAM)
    shop.choices.remove(heat.id)
    added = shop.choices.add(CHICKEN, "Rice", PICK_ONE, [("White", 0), ("Brown", 0)])
    assert min(option.id for option in added.options) > 7, "an id is never used again"


def test_a_price_change_of_an_option_is_not_charged_unseen(shop: Shop):
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, CHICKEN, 1, "2.3")
    shop.checkout.begin(SAM)
    shop.checkout.choose_fulfilment(SAM, "pickup")
    shop.checkout.choose_asap(SAM)
    seen = shop.checkout.set_phone(SAM, "+1 555 0142")
    group = shop.choices.groups(CHICKEN)[0]
    shop.choices.set_options(group.id, [("Regular", 0), ("Large", 400)])
    with pytest.raises(ShopError, match="has changed"):
        shop.checkout.confirm(SAM, seen.draft.nonce, seen.fingerprint)
    assert shop.checkout.quote(SAM).totals.subtotal == 1525


def test_portions_are_shared_between_combinations(shop: Shop):
    """Eight shanks are eight shanks, whatever comes with them."""
    shop.choices.add(LAMB, "Side", PICK_ONE, [("Rice", 0), ("Bread", 100)])
    rice, bread = (str(option.id) for option in shop.choices.groups(LAMB)[0].options)
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, LAMB, 5, rice)
    shop.carts.set(SAM, LAMB, 3, bread)
    assert shop.carts.most(SAM, shop.catalog.item(LAMB), bread) == 3
    with pytest.raises(ShopError, match="Only 8 left"):
        shop.carts.set(SAM, LAMB, 4, bread)
    order = place(shop, {})
    assert shop.catalog.item(LAMB).stock == 0
    shop.orders.move(order.id, Status.REJECTED, actor_id=9)
    assert shop.catalog.item(LAMB).stock == 8

    assert shop.orders.order_again(order) == []
    shop.catalog.set_stock(LAMB, "7")
    assert [line.problem for line in shop.carts.get(SAM).lines] == ["only 7 left"] * 2


def test_the_same_again_when_the_choice_is_gone(shop: Shop):
    order = complete(shop, place(shop, {CHICKEN: 2, 1: 1}))
    shop.choices.remove(shop.choices.groups(CHICKEN)[0].id)
    assert shop.orders.order_again(order) == ["Lemon chicken bowl (Regular, Mild)"]
    assert [line.name for line in shop.carts.get(SAM).lines] == ["Smoky lentil bowl"]
    assert shop.orders.get(order.id).lines[0].name == "Lemon chicken bowl (Regular, Mild)"


def test_totals_and_export_know_the_choices(shop: Shop):
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, CHICKEN, 1, "1.3")
    shop.carts.set(SAM, CHICKEN, 2, "2.3.5")
    complete(shop, place(shop, {}))
    today = shop.schedule.today()
    assert shop.reports.day(today).best_sellers == [("Lemon chicken bowl", 3)]
    file = io.StringIO()
    shop.reports.write_csv(file, today, today)
    assert "2 x Lemon chicken bowl (Large, Mild, Extra chicken)" in file.getvalue()


def test_a_full_order_still_fits_in_a_message(shop: Shop):
    shop.customers.seen(SAM, "Sam", None)
    extras = [(f"{number}" + "🍲" * 23, 0) for number in range(10)]

    def add_the_longest() -> None:
        item = shop.catalog.add_item(1, "🍜" * 60, 100)
        group = shop.choices.add(item.id, "Extras", PICK_ANY, extras)
        shop.carts.set(SAM, item.id, 1, ".".join(str(o.id) for o in group.options[:6]))

    for _ in range(6):
        add_the_longest()
    with pytest.raises(ShopError, match="This order is full"):
        add_the_longest()
    names = "".join(line.name for line in shop.carts.get(SAM).lines)
    assert len(names.encode("utf-16-le")) / 2 <= MAX_NAMES


def test_at_most_six_options_go_with_one_item(shop: Shop):
    many = shop.choices.add(LAMB, "Extras", PICK_ANY, [(f"Extra {n}", 0) for n in range(9)])
    everything = ".".join(str(option.id) for option in many.options)
    assert len(shop.choices.choose(LAMB, everything).options) == 6


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Regular\nLarge +2.50", [("Regular", 0), ("Large", 250)]),
        ("  Pack of  6 \n\n12 inch+ 3", [("Pack of 6", 0), ("12 inch", 300)]),
        ("Sweet + sour +1,50", [("Sweet + sour", 150)]),
    ],
)
def test_options_as_an_owner_types_them(text: str, expected: list[tuple[str, int]]):
    assert parse_options(text, Currency()) == expected


@pytest.mark.parametrize("text", ["", " \n ", "+2", "Large +much", "x" * 25, "a\nA", "a +1.234"])
def test_options_that_make_no_sense(text: str):
    with pytest.raises(ShopError):
        parse_options(text, Currency())


@pytest.mark.parametrize(
    "change",
    [
        {"extras": ["Egg +lots"]},
        {"choices": [{"name": "Size", "options": ["Only one"]}]},
        {"choices": [{"name": "Extras", "options": ["a", "b"]}], "extras": ["c"]},
        {"choices": [{"name": n, "options": ["a", "b"]} for n in "abc"], "extras": ["c"]},
    ],
)
def test_choices_in_the_settings_are_checked(change: dict[str, object]):
    raw = business().model_dump()
    raw["menu"][0]["items"][0] |= change
    with pytest.raises(ValueError, match=r"Smoky|price|at least 2"):
        Business.model_validate(raw)


def test_an_existing_shop_keeps_its_carts_and_orders(tmp_path):
    """A database from before there were choices, with an order and a full cart in it."""
    path = tmp_path / "orders.db"
    old = sqlite3.connect(path)
    old.executescript(MIGRATIONS[0] + "; PRAGMA user_version = 1;")
    old.executescript(
        """
        INSERT INTO flags VALUES ('seeded', '1');
        INSERT INTO categories VALUES (1, 'Bowls');
        INSERT INTO items VALUES (1, 1, 'Soup', '', 500, 1, 3, 0);
        INSERT INTO items VALUES (2, 1, 'Stew', '', 700, 1, NULL, 0);
        INSERT INTO customers VALUES (1, 'Sam', NULL, NULL, NULL);
        INSERT INTO cart_lines VALUES (1, 2, 4), (1, 1, 1);
        INSERT INTO orders (customer_id, nonce, status, fulfilment, name, phone, asap, subtotal,
            delivery_fee, tax, total, placed_at)
            VALUES (1, 'n', 'placed', 'pickup', 'Sam', '5550142', 1, 1700, 0, 0, 1700, 1);
        INSERT INTO order_items VALUES (1, 2, 'Stew', 700, 1, 0), (1, 1, 'Soup', 500, 2, 1);
        """
    )
    old.close()
    db = Database(path)
    shop = Shop(business(), db, TestClock())
    assert [(line.name, line.quantity) for line in shop.carts.get(1).lines] == [
        ("Stew", 4),
        ("Soup", 1),
    ]
    order = shop.orders.move(1, Status.REJECTED, actor_id=9)
    assert [(line.name, line.quantity) for line in order.lines] == [("Stew", 1), ("Soup", 2)]
    assert shop.catalog.item(1).stock == 5
    assert db.value("PRAGMA foreign_key_check") is None
    db.close()


def test_the_sample_menu_has_choices():
    assert "Large +2.50" in CONFIG.read_text(encoding="utf-8")
    groups = make_shop().choices.groups(CHICKEN)
    assert [group.name for group in groups] == ["Size", "Heat", "Extras"]
