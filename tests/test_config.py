from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from notification_bot.config import ConfigError, Settings


class ConfigTestCase(unittest.TestCase):
    def test_non_finite_interval_is_rejected(self) -> None:
        for value in ("nan", "inf", "-inf"):
            with self.subTest(value=value), patch.dict(
                os.environ,
                {"BOT_TOKEN": "123:test", "CHECK_INTERVAL_SECONDS": value},
                clear=True,
            ):
                with self.assertRaises(ConfigError):
                    Settings.from_env()

    def test_default_domain_is_configured(self) -> None:
        with patch.dict(os.environ, {"BOT_TOKEN": "123:test"}, clear=True):
            settings = Settings.from_env()

        self.assertEqual(settings.domain, "energy26.netcraze.pro")
        self.assertEqual(settings.dns_timeout, 10.0)


if __name__ == "__main__":
    unittest.main()
