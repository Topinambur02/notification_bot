from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


DEFAULT_DOMAIN = "energy26.netcraze.pro"


class ConfigError(ValueError):
    """Raised when an environment variable has an invalid value."""


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    domain: str = DEFAULT_DOMAIN
    check_interval: float = 60.0
    dns_timeout: float = 10.0
    database_path: Path = Path("data/bot.sqlite3")
    broadcast_delay: float = 0.05
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()

        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise ConfigError("Не задана обязательная переменная BOT_TOKEN")

        domain = os.getenv("MONITORED_DOMAIN", DEFAULT_DOMAIN).strip().rstrip(".")
        if not domain:
            raise ConfigError("MONITORED_DOMAIN не может быть пустым")

        check_interval = _read_positive_float("CHECK_INTERVAL_SECONDS", 60.0)
        dns_timeout = _read_positive_float("DNS_TIMEOUT_SECONDS", 10.0)
        broadcast_delay = _read_non_negative_float("BROADCAST_DELAY_SECONDS", 0.05)
        database_path = Path(
            os.getenv("DATABASE_PATH", "data/bot.sqlite3")
        ).expanduser()
        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

        return cls(
            bot_token=bot_token,
            domain=domain,
            check_interval=check_interval,
            dns_timeout=dns_timeout,
            database_path=database_path,
            broadcast_delay=broadcast_delay,
            log_level=log_level,
        )


def _read_positive_float(name: str, default: float) -> float:
    value = _read_float(name, default)
    if value <= 0:
        raise ConfigError(f"{name} должен быть больше нуля")
    return value


def _read_non_negative_float(name: str, default: float) -> float:
    value = _read_float(name, default)
    if value < 0:
        raise ConfigError(f"{name} не может быть отрицательным")
    return value


def _read_float(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default

    try:
        value = float(raw_value)
    except ValueError as error:
        raise ConfigError(f"{name} должен быть числом") from error

    if not math.isfinite(value):
        raise ConfigError(f"{name} должен быть конечным числом")
    return value
