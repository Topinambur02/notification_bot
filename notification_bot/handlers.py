from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from notification_bot.database import Database


def create_router(database: Database, domain: str) -> Router:
    router = Router(name="subscriber_commands")
    router.message.filter(F.chat.type == ChatType.PRIVATE)

    @router.message(CommandStart())
    async def start_handler(message: Message) -> None:
        if message.from_user is None:
            return

        await database.add_user(
            chat_id=message.chat.id,
            user_id=message.from_user.id,
            username=message.from_user.username,
            full_name=message.from_user.full_name,
        )
        await message.answer(
            "✅ Вы подписаны на уведомления.\n\n"
            f"Я сообщу, если изменится IP домена "
            f"<code>{html.escape(domain)}</code>."
        )

    @router.message(Command("stop"))
    async def stop_handler(message: Message) -> None:
        await database.remove_user(message.chat.id)
        await message.answer(
            "Уведомления отключены. Чтобы подписаться снова, отправьте /start."
        )

    @router.message(Command("status"))
    async def status_handler(message: Message) -> None:
        subscribed = await database.has_user(message.chat.id)
        current_ips = await database.get_dns_state(domain)
        subscription = "включены" if subscribed else "отключены"
        ip_value = ", ".join(current_ips) if current_ips else "ещё не определён"
        await message.answer(
            f"Уведомления: <b>{subscription}</b>\n"
            f"Домен: <code>{html.escape(domain)}</code>\n"
            f"Текущий IP: <code>{html.escape(ip_value)}</code>"
        )

    @router.message(Command("get_proxy"))
    async def get_proxy_handler(message: Message) -> None:
        await message.answer(
            "https://t.me/proxy?server=energy26.netcraze.pro&port=12443&secret=ee5ad8ea80f9e914c99ed6426d763c62a27777772e79612e7275"
        )

    @router.message(Command("help"))
    async def help_handler(message: Message) -> None:
        await message.answer(
            "/start — включить уведомления\n"
            "/status — посмотреть статус и текущий IP\n"
            "/stop — отключить уведомления\n"
            "/get_proxy — получить ссылку на прокси"
        )

    return router
