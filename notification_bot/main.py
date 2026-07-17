from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand

from notification_bot.config import ConfigError, Settings
from notification_bot.database import Database
from notification_bot.handlers import create_router
from notification_bot.monitor import DnsMonitor
from notification_bot.resolver import resolve_ipv4


logger = logging.getLogger(__name__)


async def run(settings: Settings) -> None:
    database = Database(settings.database_path)
    await database.initialize()

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = Dispatcher()
    dispatcher.include_router(create_router(database, settings.domain))

    monitor = DnsMonitor(
        database=database,
        bot=bot,
        domain=settings.domain,
        check_interval=settings.check_interval,
        broadcast_delay=settings.broadcast_delay,
        resolver=lambda domain: resolve_ipv4(domain, timeout=settings.dns_timeout),
    )
    stop_event = asyncio.Event()
    monitor_task = asyncio.create_task(
        monitor.run(stop_event), name="dns-monitor"
    )

    try:
        try:
            await bot.set_my_commands(
                [
                    BotCommand(command="start", description="Включить уведомления"),
                    BotCommand(command="status", description="Статус и текущий IP"),
                    BotCommand(command="stop", description="Отключить уведомления"),
                    BotCommand(command="get_proxy", description="Получить ссылку на прокси"),
                    BotCommand(command="help", description="Список команд"),
                ]
            )
        except TelegramAPIError:
            logger.exception("Не удалось установить список команд Telegram")

        logger.info(
            "Бот запущен: домен=%s, интервал=%s сек.",
            settings.domain,
            settings.check_interval,
        )
        await dispatcher.start_polling(bot, close_bot_session=False)
    finally:
        stop_event.set()
        try:
            try:
                await asyncio.wait_for(monitor_task, timeout=5)
            except asyncio.TimeoutError:
                monitor_task.cancel()
                await asyncio.gather(monitor_task, return_exceptions=True)
        finally:
            await bot.session.close()


def main() -> None:
    try:
        settings = Settings.from_env()
    except ConfigError as error:
        raise SystemExit(f"Ошибка конфигурации: {error}") from error

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        pass
