"""Тесты загрузки конфигурации."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from meter_readings.config import Config, ConfigError, load_config

VALID_CONFIG = """\
gas_account = "00000001"
electricity_account = "0000000002"
water_account = "00000003"
water_flat = "1"
"""


class LoadConfigTests(unittest.TestCase):
    def test_loads_valid_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(VALID_CONFIG, encoding="utf-8")

            config = load_config(path)

        self.assertEqual(
            config,
            Config(
                gas_account="00000001",
                electricity_account="0000000002",
                water_account="00000003",
                water_flat="1",
            ),
        )

    def test_missing_key_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('gas_account = "00000001"\n', encoding="utf-8")

            with self.assertRaises(ConfigError) as ctx:
                load_config(path)

        message = str(ctx.exception)
        self.assertIn("electricity_account", message)
        self.assertIn("water_account", message)
        self.assertIn("water_flat", message)

    def test_missing_file_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.toml"

            with self.assertRaises(ConfigError):
                load_config(path)

    def test_invalid_toml_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text("gas_account = \n", encoding="utf-8")

            with self.assertRaises(ConfigError):
                load_config(path)

    def test_empty_value_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            content = VALID_CONFIG.replace('water_flat = "1"', 'water_flat = "  "')
            path.write_text(content, encoding="utf-8")

            with self.assertRaises(ConfigError):
                load_config(path)


if __name__ == "__main__":
    unittest.main()
