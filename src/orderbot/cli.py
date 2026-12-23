"""The command line: run the bot, try it without Telegram, and look after its data."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import date
from pathlib import Path

from orderbot import __version__
from orderbot.bot.app import App
from orderbot.clock import Clock
from orderbot.config import load_business, load_settings
from orderbot.db import Database
from orderbot.errors import ConfigError
from orderbot.logs import set_up_logging
from orderbot.shop.shop import Shop

DEFAULT_CONFIG = Path("config/business.toml")
DEFAULT_DATABASE = Path("data/orderbot.db")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="orderbot", description="Take food orders through a Telegram bot."
    )
    parser.add_argument("--version", action="version", version=f"orderbot {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run the bot (needs BOT_TOKEN and OWNER_IDS)")
    run.add_argument("--verbose", action="store_true", help="log every update")

    demo = commands.add_parser("demo", help="try the bot in a browser, without Telegram")
    demo.add_argument("--port", type=int, default=8090)
    demo.add_argument("--config", type=Path, default=DEFAULT_CONFIG)

    check = commands.add_parser("check", help="check the business settings and stop")
    check.add_argument("--config", type=Path, default=None)

    export = commands.add_parser("export", help="write orders to a CSV file")
    export.add_argument("file", type=Path)
    export.add_argument("--from", dest="first", type=date.fromisoformat, metavar="YYYY-MM-DD")
    export.add_argument("--to", dest="last", type=date.fromisoformat, metavar="YYYY-MM-DD")

    backup = commands.add_parser("backup", help="copy the database, also while the bot runs")
    backup.add_argument("file", type=Path)
    return parser


def _config_path() -> Path:
    return Path(os.environ.get("ORDERBOT_CONFIG") or DEFAULT_CONFIG)


def _existing_database() -> Path:
    path = Path(os.environ.get("ORDERBOT_DB") or DEFAULT_DATABASE)
    if not path.exists():
        raise ConfigError(f"There is no database at {path} yet. Run the bot first.")
    return path


def _run(verbose: bool) -> None:
    settings = load_settings()
    business = load_business(settings.business_file)
    set_up_logging(settings.token, verbose=verbose)
    asyncio.run(App(settings, business).run())


def _check(path: Path | None) -> None:
    path = path or _config_path()
    business = load_business(path)
    items = sum(len(section.items) for section in business.menu)
    print(f"{path} is fine: {business.business.name}, {items} items to start with.")


def _export(file: Path, first: date | None, last: date | None) -> None:
    db = Database(_existing_database())
    try:
        shop = Shop(load_business(_config_path()), db, Clock())
        # The byte order mark makes Excel read accents and currency signs correctly.
        with file.open("w", newline="", encoding="utf-8-sig") as out:
            count = shop.reports.write_csv(
                out, first or date(2000, 1, 1), last or shop.schedule.today()
            )
    finally:
        db.close()
    print(f"Wrote {count} orders to {file}.")


def _backup(file: Path) -> None:
    if file.exists():
        raise ConfigError(f"{file} already exists. Choose another name.")
    db = Database(_existing_database())
    try:
        db.backup(file)
    finally:
        db.close()
    print(f"Copied the database to {file}.")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            _run(args.verbose)
        elif args.command == "demo":
            from orderbot.simulator.demo import run_demo

            asyncio.run(run_demo(load_business(args.config), args.port))
        elif args.command == "check":
            _check(args.config)
        elif args.command == "export":
            _export(args.file, args.first, args.last)
        elif args.command == "backup":
            _backup(args.file)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    return 0
