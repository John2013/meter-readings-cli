"""Тесты разбора аргументов CLI."""

from __future__ import annotations

import contextlib
import io
import unittest

from meter_readings.cli import build_parser, parse_cli_args


class CliArgumentsTests(unittest.TestCase):
    def test_short_and_long_flags(self) -> None:
        short = parse_cli_args(["-g", "29", "-H", "484", "-c", "398", "-e", "14050", "--yes"])
        self.assertEqual(short.gas, "29")
        self.assertEqual(short.hot_water, "484")
        self.assertEqual(short.cold_water, "398")
        self.assertEqual(short.electricity, "14050")
        self.assertTrue(short.yes)

        long = parse_cli_args(
            ["--gas", "29", "--hot-water", "484", "--cold-water", "398", "--electricity", "14050"]
        )
        self.assertEqual(long.gas, "29")
        self.assertEqual(long.hot_water, "484")
        self.assertEqual(long.cold_water, "398")
        self.assertEqual(long.electricity, "14050")
        self.assertFalse(long.yes)

    def test_help_lists_flags(self) -> None:
        help_text = build_parser().format_help()
        flags = (
            "-g",
            "--gas",
            "-H",
            "--hot-water",
            "-c",
            "--cold-water",
            "-e",
            "--electricity",
        )
        for flag in flags:
            self.assertIn(flag, help_text)
        self.assertIn("--yes", help_text)
        self.assertIn("--no-auto-captcha", help_text)

    def test_no_auto_captcha_flag(self) -> None:
        default = parse_cli_args([])
        self.assertFalse(default.no_auto_captcha)

        disabled = parse_cli_args(["--no-auto-captcha"])
        self.assertTrue(disabled.no_auto_captcha)

    def test_missing_value_exits_with_code_2(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            parse_cli_args(["-g"])
        self.assertEqual(ctx.exception.code, 2)

    def test_unknown_flag_exits_with_code_2(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            parse_cli_args(["--unknown", "1"])
        self.assertEqual(ctx.exception.code, 2)

    def test_help_exits_with_code_0(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            parse_cli_args(["--help"])
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
