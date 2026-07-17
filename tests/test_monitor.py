from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from notification_bot.database import Database
from notification_bot.monitor import DnsMonitor


class FakeBot:
    def __init__(self, failing_chat_id: int | None = None) -> None:
        self.failing_chat_id = failing_chat_id
        self.messages: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str) -> object:
        if chat_id == self.failing_chat_id:
            raise RuntimeError("send failed")
        self.messages.append((chat_id, text))
        return object()


class FailOnceBot:
    def __init__(self) -> None:
        self.attempts = 0
        self.messages: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str) -> object:
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("temporary send failure")
        self.messages.append((chat_id, text))
        return object()


class MutableResolver:
    def __init__(self, ips: tuple[str, ...]) -> None:
        self.ips = ips

    async def __call__(self, _domain: str) -> tuple[str, ...]:
        return self.ips


class FailingResolver:
    async def __call__(self, _domain: str) -> tuple[str, ...]:
        raise OSError("dns unavailable")


class MonitorTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp_directory.name) / "test.sqlite3")
        await self.database.initialize()
        for chat_id in (100, 200):
            await self.database.add_user(
                chat_id=chat_id,
                user_id=chat_id,
                username=None,
                full_name=str(chat_id),
            )

    async def asyncTearDown(self) -> None:
        self.temp_directory.cleanup()

    def make_monitor(
        self, resolver: MutableResolver, bot: FakeBot | None = None
    ) -> tuple[DnsMonitor, FakeBot]:
        fake_bot = bot or FakeBot()
        monitor = DnsMonitor(
            database=self.database,
            bot=fake_bot,
            domain="example.com",
            check_interval=60,
            broadcast_delay=0,
            resolver=resolver,
        )
        return monitor, fake_bot

    async def test_first_result_is_saved_without_notification(self) -> None:
        monitor, bot = self.make_monitor(MutableResolver(("192.0.2.1",)))

        self.assertFalse(await monitor.check_once())
        self.assertEqual(bot.messages, [])
        self.assertEqual(
            await self.database.get_dns_state("example.com"), ("192.0.2.1",)
        )

    async def test_order_change_is_not_reported(self) -> None:
        resolver = MutableResolver(("192.0.2.2", "192.0.2.1"))
        monitor, bot = self.make_monitor(resolver)
        await monitor.check_once()

        resolver.ips = ("192.0.2.1", "192.0.2.2", "192.0.2.1")
        self.assertFalse(await monitor.check_once())
        self.assertEqual(bot.messages, [])

    async def test_changed_ip_is_sent_to_every_user(self) -> None:
        resolver = MutableResolver(("192.0.2.1",))
        monitor, bot = self.make_monitor(resolver)
        await monitor.check_once()

        resolver.ips = ("192.0.2.2",)
        self.assertTrue(await monitor.check_once())

        self.assertEqual([chat_id for chat_id, _ in bot.messages], [100, 200])
        self.assertIn("192.0.2.1", bot.messages[0][1])
        self.assertIn("192.0.2.2", bot.messages[0][1])

    async def test_one_send_failure_does_not_stop_broadcast(self) -> None:
        resolver = MutableResolver(("192.0.2.1",))
        monitor, bot = self.make_monitor(resolver, FakeBot(failing_chat_id=100))
        await monitor.check_once()

        resolver.ips = ("192.0.2.2",)
        self.assertTrue(await monitor.check_once())
        self.assertEqual([chat_id for chat_id, _ in bot.messages], [200])
        self.assertEqual(await self.database.count_pending_deliveries(), 1)

        restarted_database = Database(self.database.path)
        await restarted_database.initialize()
        restarted_bot = FakeBot()
        restarted_monitor = DnsMonitor(
            database=restarted_database,
            bot=restarted_bot,
            domain="example.com",
            check_interval=60,
            broadcast_delay=0,
            resolver=resolver,
        )

        self.assertFalse(await restarted_monitor.check_once())
        self.assertEqual(
            [chat_id for chat_id, _ in restarted_bot.messages], [100]
        )
        self.assertEqual(await restarted_database.count_pending_deliveries(), 0)

    async def test_dns_error_does_not_overwrite_last_state(self) -> None:
        resolver = MutableResolver(("192.0.2.1",))
        monitor, _bot = self.make_monitor(resolver)
        await monitor.check_once()

        monitor.resolver = FailingResolver()
        with self.assertRaises(OSError):
            await monitor.check_once()

        self.assertEqual(
            await self.database.get_dns_state("example.com"), ("192.0.2.1",)
        )

    async def test_pending_changes_keep_per_user_order(self) -> None:
        first = ("192.0.2.1",)
        second = ("192.0.2.2",)
        third = ("192.0.2.3",)
        await self.database.update_dns_state("example.com", first)
        await self.database.update_dns_state("example.com", second)
        await self.database.update_dns_state("example.com", third)

        bot = FailOnceBot()
        monitor = DnsMonitor(
            database=self.database,
            bot=bot,
            domain="example.com",
            check_interval=60,
            broadcast_delay=0,
            resolver=MutableResolver(third),
        )

        self.assertFalse(await monitor.check_once())
        self.assertEqual([chat_id for chat_id, _ in bot.messages], [200, 200])
        self.assertEqual(await self.database.count_pending_deliveries(), 2)

        self.assertFalse(await monitor.check_once())
        messages_for_first_user = [
            text for chat_id, text in bot.messages if chat_id == 100
        ]
        self.assertEqual(len(messages_for_first_user), 2)
        self.assertIn("192.0.2.1", messages_for_first_user[0])
        self.assertIn("192.0.2.2", messages_for_first_user[1])
        self.assertEqual(await self.database.count_pending_deliveries(), 0)

    async def test_delivery_lock_prevents_duplicate_sends(self) -> None:
        first = ("192.0.2.1",)
        second = ("192.0.2.2",)
        await self.database.update_dns_state("example.com", first)
        await self.database.update_dns_state("example.com", second)
        monitor, bot = self.make_monitor(MutableResolver(second))

        await asyncio.gather(
            monitor._deliver_pending(), monitor._deliver_pending()
        )

        self.assertEqual([chat_id for chat_id, _ in bot.messages], [100, 200])
        self.assertEqual(await self.database.count_pending_deliveries(), 0)


if __name__ == "__main__":
    unittest.main()
