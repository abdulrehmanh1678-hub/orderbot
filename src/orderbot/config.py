"""Settings: secrets from the environment, everything about the business from a TOML file."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from orderbot.errors import ConfigError, ShopError
from orderbot.money import Currency
from orderbot.shop.choices import EXTRAS, MAX_GROUPS, MAX_OPTION_NAME, parse_options
from orderbot.shop.hours import WEEKDAYS, Span, parse_spans
from orderbot.shop.pricing import PriceRules

Text = Annotated[str, Field(min_length=1, max_length=200)]
Name = Annotated[str, Field(min_length=1, max_length=60)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class BusinessInfo(_Strict):
    name: Name
    about: Annotated[str, Field(max_length=300)] = ""
    address: Text
    phone: Text
    timezone: str

    @model_validator(mode="after")
    def _timezone_exists(self) -> BusinessInfo:
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"unknown timezone {self.timezone!r}") from error
        return self


class CurrencyInfo(_Strict):
    symbol: Annotated[str, Field(min_length=1, max_length=5)] = "$"
    decimals: Annotated[int, Field(ge=0, le=3)] = 2


class OrderRules(_Strict):
    pickup: bool = True
    delivery: bool = True
    prep_minutes: Annotated[int, Field(ge=0, le=720)] = 30
    slot_minutes: Annotated[int, Field(ge=15, le=240)] = 30
    days_ahead: Annotated[int, Field(ge=0, le=7)] = 2
    tax_percent: Annotated[Decimal, Field(ge=0, le=100)] = Decimal(0)
    delivery_fee: Decimal = Decimal(0)
    delivery_minimum: Decimal = Decimal(0)
    free_delivery_over: Decimal | None = None
    remind_after_minutes: Annotated[int, Field(ge=0, le=240)] = 5
    give_up_after_minutes: Annotated[int, Field(ge=0, le=1440)] = 60

    @model_validator(mode="after")
    def _makes_sense(self) -> OrderRules:
        if not (self.pickup or self.delivery):
            raise ValueError("turn on pickup, delivery or both")
        if (self.tax_percent * 100) % 1:
            raise ValueError("tax_percent can have at most two decimal places")
        return self


class SeedChoice(_Strict):
    """A question with one answer, such as the size. Options look like ``Large +2.50``."""

    name: Annotated[str, Field(min_length=1, max_length=MAX_OPTION_NAME)]
    options: Annotated[list[str], Field(min_length=2)]


class SeedItem(_Strict):
    name: Name
    price: Decimal
    description: Annotated[str, Field(max_length=300)] = ""
    stock: Annotated[int, Field(ge=0, le=9999)] | None = None
    choices: Annotated[list[SeedChoice], Field(max_length=MAX_GROUPS)] = []
    extras: list[str] = []

    @model_validator(mode="after")
    def _choices_fit(self) -> SeedItem:
        names = [choice.name.casefold() for choice in self.choices]
        if self.extras:
            names.append(EXTRAS.casefold())
        if len(names) > MAX_GROUPS:
            raise ValueError(f"{self.name} can have {MAX_GROUPS} choices at most, extras included")
        if len(set(names)) < len(names):
            raise ValueError(f"{self.name} has two choices with the same name")
        return self


class SeedCategory(_Strict):
    category: Name
    items: list[SeedItem] = []


class Business(_Strict):
    """The parsed ``business.toml``."""

    business: BusinessInfo
    currency: CurrencyInfo = CurrencyInfo()
    orders: OrderRules = OrderRules()
    hours: dict[str, str] = {}
    menu: list[SeedCategory] = []

    @model_validator(mode="after")
    def _amounts_and_hours_are_valid(self) -> Business:
        try:
            _ = self.rules
            _ = self.weekly_hours
            for category in self.menu:
                for item in category.items:
                    self.money.from_decimal(item.price)
                    for options in [*(choice.options for choice in item.choices), item.extras]:
                        if options:
                            parse_options("\n".join(options), self.money)
        except ShopError as error:
            raise ValueError(str(error)) from error
        return self

    @property
    def money(self) -> Currency:
        return Currency(self.currency.symbol, self.currency.decimals)

    @property
    def rules(self) -> PriceRules:
        convert = self.money.from_decimal
        free_over = self.orders.free_delivery_over
        return PriceRules(
            tax_basis_points=int(self.orders.tax_percent * 100),
            delivery_fee=convert(self.orders.delivery_fee),
            delivery_minimum=convert(self.orders.delivery_minimum),
            free_delivery_over=None if free_over is None else convert(free_over),
        )

    @property
    def weekly_hours(self) -> dict[int, list[Span]]:
        week: dict[int, list[Span]] = {}
        for day, text in self.hours.items():
            if day not in WEEKDAYS:
                raise ShopError(f"{day!r} is not a day. Use {', '.join(WEEKDAYS)}.")
            week[WEEKDAYS.index(day)] = parse_spans(text)
        return week


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    owner_ids: frozenset[int]
    business_file: Path
    database: Path
    api_url: str | None = None


def load_business(path: Path) -> Business:
    try:
        with path.open("rb") as file:
            raw: dict[str, Any] = tomllib.load(file, parse_float=Decimal)
    except FileNotFoundError as error:
        raise ConfigError(f"There is no settings file at {path}.") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error
    try:
        return Business.model_validate(raw)
    except ValidationError as error:
        problems = "\n".join(
            f"  {'.'.join(str(part) for part in problem['loc']) or 'file'}: {problem['msg']}"
            for problem in error.errors()
        )
        raise ConfigError(f"{path} has problems:\n{problems}") from error


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    token = env.get("BOT_TOKEN", "").strip()
    if not token:
        raise ConfigError("BOT_TOKEN is not set. Create a bot with @BotFather and copy its token.")
    if not re.fullmatch(r"\d+:[\w-]+", token):
        raise ConfigError("BOT_TOKEN doesn't look like a Telegram token (digits, a colon, text).")
    owner_text = env.get("OWNER_IDS", "")
    try:
        owners = frozenset(int(part) for part in re.split(r"[,\s]+", owner_text.strip()) if part)
    except ValueError as error:
        raise ConfigError("OWNER_IDS must be numbers separated by commas.") from error
    if not owners:
        raise ConfigError(
            "OWNER_IDS is not set, so nobody could accept orders. "
            "Start the bot with any number, send it /id, and put that number here."
        )
    if any(owner <= 0 for owner in owners):
        raise ConfigError("OWNER_IDS must be the ids of people, which are positive numbers.")
    return Settings(
        token=token,
        owner_ids=owners,
        business_file=Path(env.get("ORDERBOT_CONFIG") or "config/business.toml"),
        database=Path(env.get("ORDERBOT_DB") or "data/orderbot.db"),
        api_url=env.get("TELEGRAM_API_URL") or None,
    )
