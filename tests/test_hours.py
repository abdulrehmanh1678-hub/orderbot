from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from orderbot.errors import ShopError
from orderbot.shop.hours import Schedule, Span, parse_spans, spans_text
from tests.world import CITY, FRIDAY_NOON, TestClock, make_shop


def schedule_at(moment: datetime, hours: dict[int, str], **options: int) -> Schedule:
    shop = make_shop(clock=TestClock(moment))
    schedule = shop.schedule
    for day in range(7):
        schedule.set_day(day, parse_spans(hours.get(day, "closed")))
    for name, value in options.items():
        setattr(schedule, name, value if name == "days_ahead" else timedelta(minutes=value))
    return schedule


def local_times(schedule: Schedule) -> list[str]:
    return [f"{schedule.local(slot):%a %H:%M}" for slot in schedule.slots()]


@pytest.mark.parametrize(
    ("text", "spans"),
    [
        ("11:00-21:00", [Span(660, 1260)]),
        ("17-22:30, 11 to 14", [Span(660, 840), Span(1020, 1350)]),
        ("18:00-02:00", [Span(1080, 1560)]),
        ("00:00-24:00", [Span(0, 1440)]),
        ("9–17", [Span(540, 1020)]),
        ("Closed", []),
    ],
)
def test_parse(text: str, spans: list[Span]):
    assert parse_spans(text) == spans


@pytest.mark.parametrize(
    "text", ["", "11", "25-26", "11:75-12", "11-14, 13-15", "18-02, 01-03", "11-14;", "24:30-3"]
)
def test_parse_refuses(text: str):
    with pytest.raises(ShopError):
        parse_spans(text)


@pytest.mark.parametrize("text", ["11:00-14:00, 17:00-21:00", "18:00-02:00", "00:00-24:00"])
def test_hours_read_back_the_same(text: str):
    assert spans_text(parse_spans(text)) == text


def test_slots_start_one_prep_time_after_opening_and_end_at_closing():
    morning = FRIDAY_NOON.replace(hour=8)
    schedule = schedule_at(morning, {4: "11:00-13:00"}, days_ahead=0)
    assert local_times(schedule) == ["Fri 11:30", "Fri 12:00", "Fri 12:30", "Fri 13:00"]


def test_slots_leave_time_to_cook():
    schedule = schedule_at(FRIDAY_NOON + timedelta(minutes=1), {4: "11:00-13:30"}, days_ahead=0)
    assert local_times(schedule) == ["Fri 13:00", "Fri 13:30"]


def test_asap_ends_one_prep_time_before_closing():
    hours = {4: "11:00-13:00"}
    before = schedule_at(FRIDAY_NOON.replace(minute=29), hours)
    after = schedule_at(FRIDAY_NOON.replace(minute=31), hours)
    assert before.asap_possible()
    assert before.is_open()
    assert not after.asap_possible()
    assert after.is_open()


def test_open_past_midnight():
    night = FRIDAY_NOON.replace(day=13, hour=0, minute=59)
    schedule = schedule_at(night, {4: "18:00-02:00"}, days_ahead=0)
    assert schedule.is_open()
    assert local_times(schedule) == ["Sat 01:30", "Sat 02:00"]
    assert schedule_at(night, {5: "18:00-02:00"}).is_open() is False


def test_a_day_off_also_removes_its_late_hours():
    schedule = schedule_at(FRIDAY_NOON, {4: "18:00-02:00", 5: "closed"}, days_ahead=1)
    assert schedule.slots()
    schedule.add_day_off("2026-06-12")
    assert schedule.slots() == []


def test_always_open_is_one_window_without_a_gap_at_midnight():
    late = FRIDAY_NOON.replace(hour=23, minute=50)
    schedule = schedule_at(late, dict.fromkeys(range(7), "00:00-24:00"), days_ahead=1)
    assert schedule.asap_possible()
    times = local_times(schedule)
    assert times[0] == "Sat 00:30"
    assert times[-1] == "Sat 23:30"
    assert len(times) == len(set(times)) == 47


@pytest.mark.parametrize(
    ("day", "hours_open"),
    [(date(2026, 3, 8), 3), (date(2026, 11, 1), 5), (date(2026, 6, 14), 4)],
)
def test_nights_when_the_clocks_change(day: date, hours_open: int):
    """A shop open from midnight to four by the wall clock loses or gains an hour."""
    before = datetime(day.year, day.month, day.day, 12, tzinfo=CITY) - timedelta(days=1)
    schedule = schedule_at(before, {6: "00:00-04:00"}, prep=0, days_ahead=1)
    slots = schedule.slots()
    assert slots[-1] - slots[0] == timedelta(hours=hours_open)
    assert len(set(slots)) == len(slots) == hours_open * 2 + 1
    assert schedule.local(slots[-1]).strftime("%H:%M") == "04:00"


def test_next_opening_skips_days_off():
    schedule = schedule_at(FRIDAY_NOON, {0: "09:00-10:00", 1: "09:00-10:00"})
    schedule.add_day_off("2026-06-15")
    opening = schedule.next_opening()
    assert opening is not None
    assert schedule.time_text(opening) == "Tue 16 Jun at 09:00"


def test_a_shop_that_never_opens():
    schedule = schedule_at(FRIDAY_NOON, {})
    assert schedule.next_opening() is None
    assert schedule.slots() == []


def test_days_off_must_be_in_the_future():
    schedule = schedule_at(FRIDAY_NOON, {})
    with pytest.raises(ShopError, match="already passed"):
        schedule.add_day_off("2026-06-11")


def test_today_follows_the_shops_city_not_the_server():
    clock = TestClock(datetime(2026, 6, 13, 2, 0, tzinfo=UTC))
    schedule = make_shop(clock=clock).schedule
    assert schedule.today() == date(2026, 6, 12)
    schedule.zone = ZoneInfo("Asia/Karachi")
    assert schedule.today() == date(2026, 6, 13)
