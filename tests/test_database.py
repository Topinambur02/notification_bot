from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from notification_bot.database import Database


class DatabaseTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_directory.name) / "test.sqlite3")
        await self.database.initialize()

    async def asyncTearDown(self) -> None:
        self.temp_directory.cleanup()

    async def test_user_is_upserted_without_duplicate(self) -> None:
        await self.database.add_user(
            chat_id=10,
            user_id=10,
            username="old_name",
            full_name="First Name",
        )
        await self.database.add_user(
            chat_id=10,
            user_id=10,
            username="new_name",
            full_name="New Name",
        )

        self.assertEqual(await self.database.get_chat_ids(), [10])
        self.assertTrue(await self.database.has_user(10))

        await self.database.remove_user(10)
        self.assertFalse(await self.database.has_user(10))

    async def test_dns_state_survives_updates(self) -> None:
        first = ("192.0.2.1",)
        second = ("192.0.2.2", "192.0.2.3")

        self.assertIsNone(await self.database.update_dns_state("example.com", first))
        self.assertEqual(
            await self.database.update_dns_state("example.com", first), first
        )
        self.assertEqual(
            await self.database.update_dns_state("example.com", second), first
        )
        self.assertEqual(await self.database.get_dns_state("example.com"), second)

    async def test_concurrent_same_dns_update_creates_one_delivery_batch(self) -> None:
        first = ("192.0.2.1",)
        second = ("192.0.2.2",)
        await self.database.update_dns_state("example.com", first)
        for chat_id in (10, 20):
            await self.database.add_user(
                chat_id=chat_id,
                user_id=chat_id,
                username=None,
                full_name=str(chat_id),
            )

        results = await asyncio.gather(
            self.database.update_dns_state("example.com", second),
            self.database.update_dns_state("example.com", second),
        )

        self.assertEqual(set(results), {first, second})
        self.assertEqual(await self.database.count_pending_deliveries(), 2)


if __name__ == "__main__":
    unittest.main()
