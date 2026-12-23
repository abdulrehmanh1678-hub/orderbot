"""``orderbot demo``: the real bot, talking to the stand-in, with both chats in a browser."""

from __future__ import annotations

import tempfile
from importlib.resources import files
from pathlib import Path
from typing import Any

from aiohttp import web

from orderbot.bot.app import App
from orderbot.config import Business, Settings
from orderbot.logs import set_up_logging
from orderbot.shop.hours import WEEKDAYS
from orderbot.simulator.telegram import FakeTelegram, Person

TOKEN = "1:simulated"  # noqa: S105 - only the stand-in accepts it
OWNER = 1001
CUSTOMERS = [
    Person(2001, "Sam Rivers", "sam_rivers", phone="+1 555 0142"),
    Person(2002, "Noor Hale", None, phone="+1 555 0177"),
]


def always_open(business: Business) -> Business:
    """So that the demo works at any time of day."""
    return business.model_copy(update={"hours": dict.fromkeys(WEEKDAYS, "00:00-24:00")})


def _person_json(person: Person) -> dict[str, Any]:
    return {
        "id": person.id,
        "name": person.first_name,
        "owner": person.id == OWNER,
        "toast": person.toasts[-1] | {"number": len(person.toasts)} if person.toasts else None,
        "messages": [
            {
                "id": message.id,
                "bot": message.from_bot,
                "html": message.html if message.from_bot else None,
                "text": message.text,
                "markup": message.markup,
            }
            for message in person.messages[-60:]
        ],
    }


def demo_app(telegram: FakeTelegram) -> web.Application:
    page = files("orderbot.simulator").joinpath("page.html").read_text(encoding="utf-8")

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=page, content_type="text/html")

    async def state(request: web.Request) -> web.Response:
        return web.json_response([_person_json(person) for person in telegram.people.values()])

    async def act(request: web.Request) -> web.Response:
        body = await request.json()
        person = telegram.people[int(body["person"])]
        if "text" in body:
            text = str(body["text"]).strip()[:4096]
            if text:
                telegram.write(person, text)
        elif "contact" in body:
            telegram.share_contact(person)
        else:
            message = next(m for m in person.messages if m.id == int(body["message"]))
            telegram.press(person, message, str(body["data"]))
        return web.json_response({"ok": True})

    app = web.Application()
    app.add_routes(
        [
            *telegram.routes(),
            web.get("/", index),
            web.get("/state", state),
            web.post("/act", act),
        ]
    )
    return app


async def run_demo(business: Business, port: int) -> None:
    telegram = FakeTelegram(TOKEN)
    telegram.add_person(Person(OWNER, "Olive Marsh", "olive_marsh"))
    for customer in CUSTOMERS:
        telegram.add_person(customer)
    runner = web.AppRunner(demo_app(telegram), access_log=None, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    set_up_logging(TOKEN)
    with tempfile.TemporaryDirectory(prefix="orderbot-demo-") as folder:
        settings = Settings(
            token=TOKEN,
            owner_ids=frozenset({OWNER}),
            business_file=Path("demo"),
            database=Path(folder) / "demo.db",
            api_url=f"http://127.0.0.1:{port}",
        )
        for person in telegram.people.values():
            telegram.write(person, "/start")
        print(f"\nOpen http://127.0.0.1:{port} in a browser. Press Ctrl+C to stop.\n")
        try:
            await App(settings, always_open(business)).run()
        finally:
            await runner.cleanup()
