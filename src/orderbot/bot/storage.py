"""aiogram's conversation state, kept in the same database and transaction as everything else."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey

from orderbot.db import Database


class DatabaseStorage(BaseStorage):
    """Lets a customer finish typing an address after the bot has been restarted."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _key(key: StorageKey) -> str:
        return f"{key.chat_id}:{key.user_id}"

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        name = state.state if isinstance(state, State) else state
        self.db.execute(
            "INSERT INTO conversations (key, state, data) VALUES (?, ?, '{}') "
            "ON CONFLICT (key) DO UPDATE SET state = excluded.state",
            self._key(key),
            name,
        )

    async def get_state(self, key: StorageKey) -> str | None:
        state: str | None = self.db.value(
            "SELECT state FROM conversations WHERE key = ?", self._key(key)
        )
        return state

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO conversations (key, data) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET data = excluded.data",
            self._key(key),
            json.dumps(dict(data)),
        )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        text = self.db.value("SELECT data FROM conversations WHERE key = ?", self._key(key))
        data: dict[str, Any] = json.loads(text) if text else {}
        return data

    async def close(self) -> None:
        """The database is closed by whoever opened it."""
