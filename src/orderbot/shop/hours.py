"""Opening hours, days off, the pause switch and the times a customer can choose."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

from orderbot.clock import Clock
from orderbot.db import Database
from orderbot.errors import ShopError

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY_MINUTES = 24 * 60
# A time that was on offer stays acceptable this long while the customer finishes the order.
SLOT_GRACE = timedelta(minutes=10)

_SPAN = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(?:-|–|to)\s*(\d{1,2})(?::(\d{2}))?")


@dataclass(frozen=True, order=True)
class Span:
    """Minutes after midnight. ``closes`` goes past 1440 when closing is after midnight."""

    opens: int
    closes: int

    def __str__(self) -> str:
        return f"{_clock_text(self.opens)}-{_clock_text(self.closes)}"


def _clock_text(minutes: int) -> str:
    if minutes == DAY_MINUTES:
        return "24:00"
    minutes %= DAY_MINUTES
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _minutes(hour: str, minute: str | None) -> int:
    total = int(hour) * 60 + int(minute or 0)
    if int(minute or 0) > 59 or total > DAY_MINUTES:
        raise ShopError(f"{hour}:{minute or '00'} is not a time. Use the 24-hour clock.")
    return total


def parse_spans(text: str) -> list[Span]:
    """Read ``11:00-21:00``, ``11-14, 17-23:30``, ``18:00-02:00`` or ``closed``."""
    if text.strip().lower() == "closed":
        return []
    spans = []
    for part in text.split(","):
        match = _SPAN.fullmatch(part.strip())
        if match is None:
            raise ShopError(
                "I couldn't read those hours. Send them like 11:00-21:00, "
                "or 11:00-14:00, 17:00-22:00, or the word closed."
            )
        opens = _minutes(match[1], match[2]) % DAY_MINUTES
        closes = _minutes(match[3], match[4])
        if closes <= opens:
            closes += DAY_MINUTES
        spans.append(Span(opens, closes))
    spans.sort()
    for earlier, later in pairwise(spans):
        if later.opens < earlier.closes:
            raise ShopError(f"{earlier} and {later} overlap.")
    if spans[-1].closes > spans[0].opens + DAY_MINUTES:
        raise ShopError("Those hours add up to more than a day.")
    return spans


def spans_text(spans: list[Span]) -> str:
    return ", ".join(str(span) for span in spans) or "closed"


class Schedule:
    def __init__(
        self,
        db: Database,
        clock: Clock,
        *,
        timezone: str,
        prep_minutes: int,
        slot_minutes: int,
        days_ahead: int,
    ) -> None:
        self.db = db
        self.clock = clock
        self.zone = ZoneInfo(timezone)
        self.prep = timedelta(minutes=prep_minutes)
        self.step = timedelta(minutes=slot_minutes)
        self.days_ahead = days_ahead

    # What the owner sets

    def week(self) -> dict[int, list[Span]]:
        week: dict[int, list[Span]] = {day: [] for day in range(7)}
        for row in self.db.all("SELECT * FROM hours ORDER BY weekday, opens"):
            week[row["weekday"]].append(Span(row["opens"], row["closes"]))
        return week

    def set_day(self, weekday: int, spans: list[Span]) -> None:
        self.db.execute("DELETE FROM hours WHERE weekday = ?", weekday)
        for span in spans:
            self.db.execute(
                "INSERT INTO hours (weekday, opens, closes) VALUES (?, ?, ?)",
                weekday,
                span.opens,
                span.closes,
            )

    def days_off(self) -> list[date]:
        rows = self.db.all(
            "SELECT day FROM days_off WHERE day >= ? ORDER BY day", self.today().isoformat()
        )
        return [date.fromisoformat(row["day"]) for row in rows]

    def add_day_off(self, text: str) -> date:
        try:
            day = date.fromisoformat(text.strip())
        except ValueError as error:
            raise ShopError("Send the date as year-month-day, like 2027-01-01.") from error
        if day < self.today():
            raise ShopError("That day has already passed.")
        self.db.execute("INSERT OR IGNORE INTO days_off (day) VALUES (?)", day.isoformat())
        return day

    def remove_day_off(self, day: date) -> None:
        self.db.execute("DELETE FROM days_off WHERE day = ?", day.isoformat())

    @property
    def paused(self) -> bool:
        return bool(self.db.value("SELECT value = '1' FROM flags WHERE name = 'paused'"))

    def set_paused(self, paused: bool) -> None:
        self.db.execute(
            "INSERT INTO flags (name, value) VALUES ('paused', ?) "
            "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
            "1" if paused else "0",
        )

    # What follows from it

    def local(self, moment: datetime | int) -> datetime:
        if isinstance(moment, int):
            moment = datetime.fromtimestamp(moment, UTC)
        return moment.astimezone(self.zone)

    def today(self) -> date:
        return self.local(self.clock.now()).date()

    def _at(self, day: date, minutes: int) -> datetime:
        """The moment a wall clock in the shop's city shows this time."""
        day += timedelta(days=minutes // DAY_MINUTES)
        minutes %= DAY_MINUTES
        wall = datetime.combine(day, time(minutes // 60, minutes % 60), tzinfo=self.zone)
        return wall.astimezone(UTC)

    def _windows(self, first: date, last: date) -> list[tuple[datetime, datetime]]:
        week = self.week()
        off = {row["day"] for row in self.db.all("SELECT day FROM days_off")}
        windows: list[tuple[datetime, datetime]] = []
        day = first
        while day <= last:
            if day.isoformat() not in off:
                for span in week[day.weekday()]:
                    opens, closes = self._at(day, span.opens), self._at(day, span.closes)
                    if windows and opens <= windows[-1][1]:
                        # Open through midnight: one long window, not two.
                        windows[-1] = (windows[-1][0], max(closes, windows[-1][1]))
                    else:
                        windows.append((opens, closes))
            day += timedelta(days=1)
        return windows

    def _upcoming(self) -> list[tuple[datetime, datetime]]:
        """Windows from yesterday, which may still be open, to a day past the last one offered."""
        today = self.today()
        return self._windows(today - timedelta(days=1), today + timedelta(days=self.days_ahead + 1))

    def within_hours(self) -> bool:
        now = self.clock.now()
        return any(opens <= now < closes for opens, closes in self._upcoming())

    def is_open(self) -> bool:
        return not self.paused and self.within_hours()

    def next_opening(self) -> datetime | None:
        now = self.clock.now()
        today = self.today()
        for opens, _ in self._windows(today, today + timedelta(days=14)):
            if opens > now:
                return opens
        return None

    def asap_possible(self) -> bool:
        """Open now, with enough time left to make the food before closing."""
        now = self.clock.now()
        return not self.paused and any(
            opens <= now and now + self.prep <= closes for opens, closes in self._upcoming()
        )

    def slots(self, *, grace: timedelta = timedelta(0)) -> list[datetime]:
        """Times on offer. The kitchen starts at opening, so the first is one prep time later."""
        if self.paused:
            return []
        now = self.clock.now()
        last_day = self.today() + timedelta(days=self.days_ahead)
        found = []
        for opens, closes in self._upcoming():
            earliest = max(now - grace, opens) + self.prep
            slot = opens
            while slot <= closes:
                if slot >= earliest and self.local(slot).date() <= last_day:
                    found.append(slot)
                slot += self.step
        return found

    def slot_days(self) -> dict[date, list[datetime]]:
        days: dict[date, list[datetime]] = {}
        for slot in self.slots():
            days.setdefault(self.local(slot).date(), []).append(slot)
        return days

    def slot_still_good(self, due_at: int) -> bool:
        return any(int(slot.timestamp()) == due_at for slot in self.slots(grace=SLOT_GRACE))

    # Words for times

    def day_text(self, day: date) -> str:
        offset = (day - self.today()).days
        if offset == 0:
            return "today"
        if offset == 1:
            return "tomorrow"
        return f"{day:%a} {day.day} {day:%b}"

    def time_text(self, moment: datetime | int, *, about: bool = False) -> str:
        local = self.local(moment)
        return f"{self.day_text(local.date())} at {'about ' if about else ''}{local:%H:%M}"
