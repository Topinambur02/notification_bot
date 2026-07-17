from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)

from notification_bot.database import Database, PendingDelivery
from notification_bot.resolver import resolve_ipv4


logger = logging.getLogger(__name__)
Resolver = Callable[[str], Awaitable[tuple[str, ...]]]


class MessageSender(Protocol):
    async def send_message(self, chat_id: int, text: str) -> object: ...


class DnsMonitor:
    def __init__(
        self,
        *,
        database: Database,
        bot: MessageSender,
        domain: str,
        check_interval: float,
        broadcast_delay: float = 0.05,
        resolver: Resolver = resolve_ipv4,
    ) -> None:
        self.database = database
        self.bot = bot
        self.domain = domain
        self.check_interval = check_interval
        self.broadcast_delay = broadcast_delay
        self.resolver = resolver
        self._delivery_lock = asyncio.Lock()

    async def check_once(self) -> bool:
        """Check DNS once. Return True only when a change was detected."""

        await self._deliver_pending()
        resolved_ips = await self.resolver(self.domain)
        current_ips = tuple(
            sorted(set(resolved_ips), key=ipaddress.ip_address)
        )
        if not current_ips:
            raise ValueError(f"DNS не вернул A-записи для {self.domain}")

        previous_ips = await self.database.update_dns_state(self.domain, current_ips)

        if previous_ips is None:
            logger.info(
                "Сохранено начальное DNS-состояние %s: %s",
                self.domain,
                ", ".join(current_ips),
            )
            return False

        if previous_ips == current_ips:
            logger.debug("IP домена %s не изменился", self.domain)
            return False

        logger.warning(
            "IP домена %s изменился: %s -> %s",
            self.domain,
            ", ".join(previous_ips),
            ", ".join(current_ips),
        )
        await self._deliver_pending()
        return True

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            started_at = asyncio.get_running_loop().time()
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Не удалось проверить DNS для %s", self.domain)

            elapsed = asyncio.get_running_loop().time() - started_at
            delay = max(0.0, self.check_interval - elapsed)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _deliver_pending(self) -> None:
        async with self._delivery_lock:
            await self._deliver_pending_locked()

    async def _deliver_pending_locked(self) -> None:
        deliveries = await self.database.get_pending_deliveries()
        completed = 0
        blocked_chat_ids: set[int] = set()

        for index, delivery in enumerate(deliveries):
            if delivery.chat_id in blocked_chat_ids:
                continue

            message = self._format_change_message(delivery)
            delivered = await self._send_to_user(delivery.chat_id, message)
            if delivered:
                await self.database.mark_delivery_sent(
                    delivery.change_id, delivery.chat_id
                )
                completed += 1
            else:
                # Keep later changes for this chat pending so messages cannot
                # arrive in reverse chronological order.
                blocked_chat_ids.add(delivery.chat_id)

            if self.broadcast_delay > 0 and index < len(deliveries) - 1:
                await asyncio.sleep(self.broadcast_delay)

        if deliveries:
            logger.info(
                "Обработано отложенных уведомлений: %d/%d",
                completed,
                len(deliveries),
            )

    async def _send_to_user(self, chat_id: int, message: str) -> bool:
        for attempt in range(2):
            try:
                await self.bot.send_message(chat_id=chat_id, text=message)
                return True
            except TelegramRetryAfter as error:
                if attempt == 1:
                    logger.warning(
                        "Telegram повторно ограничил отправку в чат %s", chat_id
                    )
                    return False
                logger.warning(
                    "Telegram просит подождать %.1f сек. перед отправкой в чат %s",
                    error.retry_after,
                    chat_id,
                )
                await asyncio.sleep(error.retry_after)
            except TelegramForbiddenError:
                logger.info("Чат %s больше недоступен, удаляю его из базы", chat_id)
                await self.database.remove_user(chat_id)
                return False
            except TelegramBadRequest as error:
                logger.exception("Telegram отклонил сообщение для чата %s", chat_id)
                message_text = error.message.lower()
                if "chat not found" in message_text or "user is deactivated" in message_text:
                    await self.database.remove_user(chat_id)
                return False
            except Exception:
                logger.exception("Не удалось отправить уведомление в чат %s", chat_id)
                return False

        return False

    @staticmethod
    def _format_change_message(delivery: PendingDelivery) -> str:
        old_value = html.escape(", ".join(delivery.previous_ips))
        new_value = html.escape(", ".join(delivery.current_ips))
        domain = html.escape(delivery.domain)
        return (
            "⚠️ <b>IP-адрес домена изменился</b>\n\n"
            f"Домен: <code>{domain}</code>\n"
            f"Было: <code>{old_value}</code>\n"
            f"Стало: <code>{new_value}</code>"
        )
