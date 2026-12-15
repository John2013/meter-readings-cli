"""Тесты загрузки конфигурации."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from meter_readings.config import Config, ConfigError, load_config
from tests.config_fixture import CONFIG

VALID_CONFIG = (
    f'gas_account = "{CONFIG.gas_account}"\n'
    f'electricity_account = "{CONFIG.electricity_account}"\n'
    f'water_account = "{CONFIG.water_account}"\n'
    f'flat = "{CONFIG.flat}"\n'
)


class LoadConfigTests(unittest.TestCase):
    def test_loads_valid_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(VALID_CONFIG, encoding="utf-8")

            config = load_config(path)

        self.assertEqual(
            config,
            Config(
                gas_account=CONFIG.gas_account,
                electricity_account=CONFIG.electricity_account,
                water_account=CONFIG.water_account,
                flat=CONFIG.flat,
            ),
        )

    def test_missing_key_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text(f'gas_account = "{CONFIG.gas_account}"\n', encoding="utf-8")

            with self.assertRaises(ConfigError) as ctx:
                load_config(path)

        message = str(ctx.exception)
        self.assertIn("electricity_account", message)
        self.assertIn("water_account", message)
        self.assertIn("flat", message)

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
            content = VALID_CONFIG.replace(f'flat = "{CONFIG.flat}"', 'flat = "  "')
            path.write_text(content, encoding="utf-8")

            with self.assertRaises(ConfigError):
                load_config(path)


if __name__ == "__main__":
    unittest.main()
