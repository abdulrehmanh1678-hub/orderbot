from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import pytest

from orderbot.shop.shop import Shop
from tests.world import OPENED, World, business, make_shop


@pytest.fixture(autouse=True)
def close_databases() -> Iterator[None]:
    yield
    while OPENED:
        OPENED.pop().close()


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """The demo sets up logging for the whole process, which mustn't reach other tests."""
    root, events = logging.getLogger(), logging.getLogger("aiogram.event")
    handlers, levels = root.handlers[:], (root.level, events.level)
    yield
    root.handlers[:] = handlers
    root.setLevel(levels[0])
    events.setLevel(levels[1])


@pytest.fixture
def shop() -> Shop:
    return make_shop()


@pytest.fixture
async def make_world(tmp_path: Path) -> AsyncIterator[Callable[..., Awaitable[World]]]:
    worlds = []

    async def make(owners: int = 1, start: bool = True, **orders: object) -> World:
        world = World(tmp_path, business(**orders), owners)
        await world.open()
        worlds.append(world)
        if start:
            await world.start_bot()
            for owner in world.owners:
                await owner.say("/start")
        return world

    yield make
    for world in worlds:
        await world.close()


@pytest.fixture
async def world(make_world: Callable[..., Awaitable[World]]) -> World:
    return await make_world()
