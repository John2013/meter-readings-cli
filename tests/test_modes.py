"""Тесты выбора режима и проверки аргументов."""

from __future__ import annotations

import unittest
from decimal import Decimal

from meter_readings.cli import (
    ArgumentError,
    RunMode,
    build_options,
    parse_cli_args,
)
from meter_readings.models import MeterKind, Service


def options_for(argv: list[str]):
    return build_options(parse_cli_args(argv))


class CliModesTests(unittest.TestCase):
    def test_no_reading_args_is_interactive(self) -> None:
        options = options_for([])
        self.assertEqual(options.mode, RunMode.INTERACTIVE)
        self.assertEqual(options.selected_services, set())
        self.assertEqual(options.readings, {})
        self.assertFalse(options.yes)
        self.assertTrue(options.auto_captcha)

    def test_single_gas_argument_selects_only_gas(self) -> None:
        options = options_for(["-g", "29"])
        self.assertEqual(options.mode, RunMode.ARGS)
        self.assertEqual(options.selected_services, {Service.GAS})
        self.assertEqual(options.readings[MeterKind.GAS].value, Decimal("29"))
        self.assertNotIn(MeterKind.HOT_WATER, options.readings)
        self.assertNotIn(MeterKind.COLD_WATER, options.readings)
        self.assertNotIn(Service.WATER, options.selected_services)
        self.assertNotIn(Service.ELECTRICITY, options.selected_services)

    def test_gas_and_both_water_select_gas_and_water(self) -> None:
        options = options_for(["-g", "29", "-H", "484", "-c", "398"])
        self.assertEqual(options.mode, RunMode.ARGS)
        self.assertEqual(options.selected_services, {Service.GAS, Service.WATER})
        self.assertEqual(options.readings[MeterKind.HOT_WATER].text, "484")
        self.assertEqual(options.readings[MeterKind.COLD_WATER].text, "398")

    def test_only_one_water_argument_raises_error(self) -> None:
        with self.assertRaises(ArgumentError):
            options_for(["-H", "484"])
        with self.assertRaises(ArgumentError):
            options_for(["-c", "398"])

    def test_invalid_argument_raises_error(self) -> None:
        with self.assertRaises(ArgumentError):
            options_for(["-g", "abc"])
        with self.assertRaises(ArgumentError):
            options_for(["-H", "484", "-c", "-1"])
        with self.assertRaises(ArgumentError):
            options_for(["-e", "abc"])

    def test_electricity_argument_marks_service_selected(self) -> None:
        options = options_for(["-e", "14050"])
        self.assertEqual(options.selected_services, {Service.ELECTRICITY})
        self.assertEqual(options.readings[MeterKind.ELECTRICITY].text, "14050")

    def test_yes_flag_is_preserved(self) -> None:
        options = options_for(["-g", "29", "--yes"])
        self.assertTrue(options.yes)

    def test_no_auto_captcha_flag_is_preserved(self) -> None:
        interactive = options_for(["--no-auto-captcha"])
        self.assertFalse(interactive.auto_captcha)

        args_mode = options_for(["-g", "29", "--no-auto-captcha"])
        self.assertFalse(args_mode.auto_captcha)


if __name__ == "__main__":
    unittest.main()
