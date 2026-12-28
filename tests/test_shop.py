"""The business rules on their own, without a bot."""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import date, datetime, timedelta

import pytest

from orderbot.db import Database
from orderbot.errors import ShopError
from orderbot.shop.checkout import QuoteChanged
from orderbot.shop.customers import clean_address, clean_phone
from orderbot.shop.orders import AlreadyDone, Order, Status
from orderbot.shop.shop import Shop
from tests.world import CITY, FRIDAY_NOON, TestClock, business, make_shop

SAM = 1


def place(shop: Shop, cart: dict[int, int], *, delivery: bool = False, note: str = "") -> Order:
    shop.customers.seen(SAM, "Sam", None)
    for item, quantity in cart.items():
        shop.carts.set(SAM, item, quantity, shop.choices.choose(item).code)
    shop.checkout.begin(SAM)
    shop.checkout.choose_fulfilment(SAM, "delivery" if delivery else "pickup")
    if delivery:
        shop.checkout.set_address(SAM, "5 Sample Road")
    shop.checkout.choose_asap(SAM)
    shop.checkout.set_note(SAM, note)
    quote = shop.checkout.set_phone(SAM, "+1 555 0142")
    return shop.checkout.confirm(SAM, quote.draft.nonce, quote.fingerprint).order


def complete(shop: Shop, order: Order) -> Order:
    while (target := shop.orders.get(order.id).next_status) is not None:
        order = shop.orders.move(order.id, target, actor_id=9)
    return order


def test_the_stages_of_pickup_and_delivery(shop: Shop):
    for delivery, stages in (
        (False, ["placed", "accepted", "preparing", "ready", "completed"]),
        (True, ["placed", "accepted", "preparing", "ready", "on_the_way", "completed"]),
    ):
        order = complete(shop, place(shop, {1: 2}, delivery=delivery))
        rows = shop.db.all("SELECT status FROM order_events WHERE order_id = ?", order.id)
        assert [row["status"] for row in rows] == stages


@pytest.mark.parametrize("start", list(Status))
@pytest.mark.parametrize("target", list(Status))
def test_every_change_of_stage_is_allowed_or_refused(shop: Shop, start: Status, target: Status):
    order = place(shop, {1: 1})
    shop.db.execute("UPDATE orders SET status = ? WHERE id = ?", start, order.id)
    forward = {
        Status.PLACED: Status.ACCEPTED,
        Status.ACCEPTED: Status.PREPARING,
        Status.PREPARING: Status.READY,
        Status.READY: Status.COMPLETED,
    }
    allowed = (
        forward.get(start) is target
        or (start is Status.PLACED and target is Status.REJECTED)
        or (not start.finished and target is Status.CANCELLED)
    )
    if allowed:
        assert shop.orders.move(order.id, target, actor_id=9).status is target
        return
    with pytest.raises(AlreadyDone if start is target else ShopError):
        shop.orders.move(order.id, target, actor_id=9)
    assert shop.orders.get(order.id).status is start


def test_orders_keep_the_prices_and_names_they_were_placed_with(shop: Shop):
    order = place(shop, {1: 2})
    shop.catalog.set_price(1, 1)
    shop.catalog.rename_item(1, "Something else")
    shop.catalog.archive_item(1)
    kept = shop.orders.get(order.id)
    assert (kept.lines[0].name, kept.lines[0].unit_price) == ("Smoky lentil bowl", 950)
    assert kept.totals == order.totals


@pytest.mark.parametrize("end", [Status.REJECTED, Status.CANCELLED])
def test_limited_portions_go_back_when_an_order_falls_through(shop: Shop, end: Status):
    order = place(shop, {4: 3, 1: 1})
    assert shop.catalog.item(4).stock == 5
    shop.catalog.set_stock(1, "10")  # Limited only after the order was placed.
    shop.orders.move(order.id, end, actor_id=9)
    assert shop.catalog.item(4).stock == 8
    assert shop.catalog.item(1).stock == 10


def test_lifting_a_limit_stays_lifted(shop: Shop):
    order = place(shop, {4: 3})
    shop.catalog.set_stock(4, "no limit")
    shop.orders.move(order.id, Status.REJECTED, actor_id=9)
    assert shop.catalog.item(4).stock is None


@pytest.mark.parametrize(
    "change",
    [
        lambda shop: shop.catalog.set_price(1, 1000),
        lambda shop: shop.catalog.rename_item(1, "New name"),
        lambda shop: shop.carts.set(SAM, 1, 3),
        lambda shop: shop.checkout.set_address(SAM, "6 Sample Road"),
        lambda shop: shop.checkout.set_phone(SAM, "+1 555 0199"),
        lambda shop: shop.checkout.set_note(SAM, "Changed"),
        lambda shop: shop.checkout.choose_fulfilment(SAM, "pickup"),
        lambda shop: shop.checkout.choose_slot(SAM, int(shop.schedule.slots()[3].timestamp())),
    ],
)
def test_confirming_an_outdated_screen_is_refused(shop: Shop, change):
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, 1, 2)
    shop.checkout.begin(SAM)
    shop.checkout.choose_fulfilment(SAM, "delivery")
    shop.checkout.set_address(SAM, "5 Sample Road")
    shop.checkout.choose_asap(SAM)
    seen = shop.checkout.set_phone(SAM, "+1 555 0142")
    change(shop)
    with pytest.raises(QuoteChanged):
        shop.checkout.confirm(SAM, seen.draft.nonce, seen.fingerprint)
    assert shop.orders.recent(SAM) == []


def test_a_shop_with_only_one_way_to_get_food_does_not_ask():
    shop = make_shop(business(delivery=False))
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, 1, 1)
    assert shop.checkout.begin(SAM).draft.fulfilment == "pickup"
    with pytest.raises(ShopError, match="isn't offered"):
        shop.checkout.choose_fulfilment(SAM, "delivery")

    shop = make_shop(business(pickup=False))
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, 1, 1)
    with pytest.raises(ShopError, match=r"Delivery starts at \$15.00"):
        shop.checkout.begin(SAM)


def test_cart_limits(shop: Shop):
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, 1, 20)
    with pytest.raises(ShopError, match="20 of one item"):
        shop.carts.set(SAM, 1, 21)
    with pytest.raises(ShopError, match="Only 8 left"):
        shop.carts.set(SAM, 4, 9)
    for number in range(19):
        shop.carts.set(SAM, shop.catalog.add_item(1, f"Extra {number}", 100).id, 1)
    with pytest.raises(ShopError, match="20 different items"):
        shop.carts.set(SAM, 2, 1)


def test_a_day_ends_at_midnight_in_the_shops_city():
    clock = TestClock(datetime(2026, 6, 12, 21, 0, tzinfo=CITY))
    shop = make_shop(clock=clock)
    late, later = place(shop, {1: 1}), place(shop, {1: 2})
    clock.set(datetime(2026, 6, 12, 23, 59, 30, tzinfo=CITY))
    complete(shop, late)
    clock.set(datetime(2026, 6, 13, 0, 0, 30, tzinfo=CITY))
    complete(shop, later)
    assert shop.reports.day(date(2026, 6, 12)).subtotal == 950
    assert shop.reports.day(date(2026, 6, 13)).subtotal == 1900


def test_the_day_adds_up_to_its_orders(shop: Shop):
    orders = [
        complete(shop, place(shop, cart, delivery=delivery))
        for cart, delivery in [({1: 1}, False), ({2: 2, 5: 1}, True), ({3: 4}, True)]
    ]
    report = shop.reports.day(shop.schedule.today())
    assert report.total == sum(order.totals.total for order in orders)
    assert (report.completed, report.pickup, report.delivery) == (3, 1, 2)
    assert report.delivery_fees == 350
    assert report.best_sellers[0] == ("Lemon chicken bowl", 4)


def test_csv_export(shop: Shop):
    complete(shop, place(shop, {1: 2, 5: 1}, delivery=True, note='=HYPERLINK("x")'))
    file = io.StringIO()
    today = shop.schedule.today()
    assert shop.reports.write_csv(file, today, today) == 1
    rows = list(csv.DictReader(io.StringIO(file.getvalue())))
    assert rows[0]["items"] == "2 x Smoky lentil bowl; 1 x Garlic flatbread"
    assert rows[0]["total"] == "28.34"
    assert rows[0]["note"] == '\'=HYPERLINK("x")', "a spreadsheet must not run it"
    yesterday = today - timedelta(days=1)
    assert shop.reports.write_csv(io.StringIO(), yesterday, yesterday) == 0


@pytest.mark.parametrize("text", ["12345", "phone 5550100", "+1 555 0100 ext 5", "1" * 16, ""])
def test_phone_refused(text: str):
    with pytest.raises(ShopError):
        clean_phone(text)


def test_details_are_tidied():
    assert clean_phone("  +1  (555) 010-0100 ") == "+1 (555) 010-0100"
    assert clean_address(" 5 Sample  Road,\n\n Flat 2 ") == "5 Sample Road, Flat 2"
    for bad in ("5 Rd", "x" * 201):
        with pytest.raises(ShopError):
            clean_address(bad)


def test_the_menu_is_only_copied_in_once(tmp_path):
    first = Shop(business(), Database(tmp_path / "a.db"), TestClock())
    first.catalog.set_price(1, 1111)
    first.catalog.archive_item(2)
    first.db.close()
    again = Shop(business(), Database(tmp_path / "a.db"), TestClock())
    assert again.catalog.item(1).price == 1111
    assert len(again.catalog.items(1)) == 3


def test_removing_a_section_keeps_old_orders_readable(shop: Shop):
    order = place(shop, {9: 1})
    for item in shop.catalog.items(4):
        shop.catalog.archive_item(item.id)
    shop.catalog.remove_category(4)
    assert shop.orders.get(order.id).lines[0].name == "Mint lemonade"
    assert [category.name for category in shop.catalog.categories()][-1] == "Puddings"


def test_the_database_refuses_impossible_numbers(shop: Shop):
    order = place(shop, {1: 1})
    for statement in (
        "UPDATE items SET stock = -1 WHERE id = 4",
        "UPDATE items SET price = -1 WHERE id = 1",
        "UPDATE orders SET total = total + 1",
        "UPDATE order_items SET quantity = 0",
        "INSERT INTO cart_lines (customer_id, item_id, quantity) VALUES (1, 999, 1)",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            shop.db.execute(statement)
    assert shop.orders.get(order.id) == order


def test_transactions_do_not_nest(shop: Shop):
    with shop.db.transaction(), pytest.raises(RuntimeError), shop.db.transaction():
        pass


def test_a_newer_database_is_refused(tmp_path):
    db = Database(tmp_path / "new.db")
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError, match="newer version"):
        Database(tmp_path / "new.db")


def test_too_late_for_asap(shop: Shop):
    shop.clock.set(FRIDAY_NOON.replace(hour=21, minute=45))
    shop.customers.seen(SAM, "Sam", None)
    shop.carts.set(SAM, 1, 1)
    shop.checkout.begin(SAM)
    with pytest.raises(ShopError, match="too late"):
        shop.checkout.choose_asap(SAM)
