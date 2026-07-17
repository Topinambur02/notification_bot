from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator

import aiosqlite


@dataclass(frozen=True, slots=True)
class PendingDelivery:
    change_id: int
    chat_id: int
    domain: str
    previous_ips: tuple[str, ...]
    current_ips: tuple[str, ...]


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

        async with self._connection() as connection:
            await connection.execute("PRAGMA journal_mode = WAL")
            await connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    chat_id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    username TEXT,
                    full_name TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_users_user_id ON users(user_id);

                CREATE TABLE IF NOT EXISTS dns_state (
                    domain TEXT PRIMARY KEY,
                    ips_json TEXT NOT NULL,
                    checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS dns_changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    domain TEXT NOT NULL,
                    previous_ips_json TEXT NOT NULL,
                    current_ips_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS notification_deliveries (
                    change_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    PRIMARY KEY (change_id, chat_id),
                    FOREIGN KEY (change_id) REFERENCES dns_changes(id)
                        ON DELETE CASCADE,
                    FOREIGN KEY (chat_id) REFERENCES users(chat_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_deliveries_chat_id
                    ON notification_deliveries(chat_id);
                """
            )
            await connection.commit()

    async def add_user(
        self,
        *,
        chat_id: int,
        user_id: int,
        username: str | None,
        full_name: str,
    ) -> None:
        async with self._connection() as connection:
            await connection.execute(
                """
                INSERT INTO users (chat_id, user_id, username, full_name)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    username = excluded.username,
                    full_name = excluded.full_name,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (chat_id, user_id, username, full_name),
            )
            await connection.commit()

    async def remove_user(self, chat_id: int) -> None:
        async with self._connection() as connection:
            await connection.execute("DELETE FROM users WHERE chat_id = ?", (chat_id,))
            await self._delete_empty_changes(connection)
            await connection.commit()

    async def has_user(self, chat_id: int) -> bool:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "SELECT 1 FROM users WHERE chat_id = ? LIMIT 1", (chat_id,)
            )
            row = await cursor.fetchone()
            return row is not None

    async def get_chat_ids(self) -> list[int]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "SELECT chat_id FROM users ORDER BY chat_id"
            )
            rows = await cursor.fetchall()
            return [int(row["chat_id"]) for row in rows]

    async def get_dns_state(self, domain: str) -> tuple[str, ...] | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "SELECT ips_json FROM dns_state WHERE domain = ?", (domain,)
            )
            row = await cursor.fetchone()

        if row is None:
            return None
        return _decode_ips(row["ips_json"])

    async def update_dns_state(
        self, domain: str, ips: tuple[str, ...]
    ) -> tuple[str, ...] | None:
        """Persist a DNS result and return the previously stored value."""

        encoded_ips = json.dumps(ips, ensure_ascii=True)

        async with self._connection() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            cursor = await connection.execute(
                "SELECT ips_json FROM dns_state WHERE domain = ?", (domain,)
            )
            row = await cursor.fetchone()

            if row is None:
                previous = None
                await connection.execute(
                    "INSERT INTO dns_state (domain, ips_json) VALUES (?, ?)",
                    (domain, encoded_ips),
                )
            else:
                previous = _decode_ips(row["ips_json"])
                if previous == ips:
                    await connection.execute(
                        """
                        UPDATE dns_state
                        SET checked_at = CURRENT_TIMESTAMP
                        WHERE domain = ?
                        """,
                        (domain,),
                    )
                else:
                    await connection.execute(
                        """
                        UPDATE dns_state
                        SET ips_json = ?,
                            checked_at = CURRENT_TIMESTAMP,
                            changed_at = CURRENT_TIMESTAMP
                        WHERE domain = ?
                        """,
                        (encoded_ips, domain),
                    )
                    change_cursor = await connection.execute(
                        """
                        INSERT INTO dns_changes (
                            domain, previous_ips_json, current_ips_json
                        )
                        VALUES (?, ?, ?)
                        """,
                        (domain, json.dumps(previous), encoded_ips),
                    )
                    change_id = change_cursor.lastrowid
                    if change_id is None:
                        raise RuntimeError("SQLite не вернул id DNS-изменения")
                    await connection.execute(
                        """
                        INSERT INTO notification_deliveries (change_id, chat_id)
                        SELECT ?, chat_id FROM users
                        """,
                        (change_id,),
                    )
                    await self._delete_empty_changes(connection)

            await connection.commit()
            return previous

    async def get_pending_deliveries(self) -> list[PendingDelivery]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT
                    delivery.change_id,
                    delivery.chat_id,
                    change.domain,
                    change.previous_ips_json,
                    change.current_ips_json
                FROM notification_deliveries AS delivery
                JOIN dns_changes AS change ON change.id = delivery.change_id
                ORDER BY delivery.change_id, delivery.chat_id
                """
            )
            rows = await cursor.fetchall()

        return [
            PendingDelivery(
                change_id=int(row["change_id"]),
                chat_id=int(row["chat_id"]),
                domain=str(row["domain"]),
                previous_ips=_decode_ips(row["previous_ips_json"]),
                current_ips=_decode_ips(row["current_ips_json"]),
            )
            for row in rows
        ]

    async def mark_delivery_sent(self, change_id: int, chat_id: int) -> None:
        async with self._connection() as connection:
            await connection.execute(
                """
                DELETE FROM notification_deliveries
                WHERE change_id = ? AND chat_id = ?
                """,
                (change_id, chat_id),
            )
            await self._delete_empty_changes(connection)
            await connection.commit()

    async def count_pending_deliveries(self) -> int:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "SELECT COUNT(*) AS count FROM notification_deliveries"
            )
            row = await cursor.fetchone()
            return int(row["count"])

    @staticmethod
    async def _delete_empty_changes(connection: aiosqlite.Connection) -> None:
        await connection.execute(
            """
            DELETE FROM dns_changes
            WHERE NOT EXISTS (
                SELECT 1
                FROM notification_deliveries
                WHERE notification_deliveries.change_id = dns_changes.id
            )
            """
        )

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[aiosqlite.Connection]:
        connection = await aiosqlite.connect(self.path)
        connection.row_factory = aiosqlite.Row
        try:
            await connection.execute("PRAGMA busy_timeout = 5000")
            await connection.execute("PRAGMA foreign_keys = ON")
            yield connection
        finally:
            await connection.close()


def _decode_ips(value: str) -> tuple[str, ...]:
    decoded = json.loads(value)
    if not isinstance(decoded, list) or not all(isinstance(ip, str) for ip in decoded):
        raise ValueError("Некорректное значение ips_json в таблице dns_state")
    return tuple(decoded)
