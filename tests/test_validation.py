"""Тесты моделей и проверки форматов показаний."""

from __future__ import annotations

import unittest
from decimal import Decimal

from meter_readings.models import (
    InvalidReadingError,
    MeterKind,
    parse_gas_reading,
    parse_reading,
    parse_water_reading,
)


class ReadingValidationTests(unittest.TestCase):
    def test_valid_gas_readings(self) -> None:
        self.assertEqual(parse_gas_reading("29").text, "29")
        self.assertEqual(parse_gas_reading(" 007 ").text, "7")
        self.assertEqual(parse_gas_reading("0").value, Decimal("0"))
        self.assertEqual(parse_gas_reading("29").value, Decimal("29"))

    def test_invalid_gas_readings(self) -> None:
        for raw in ("", "abc", "-1", "1.5", "1,5", "2 9"):
            with self.subTest(raw=raw), self.assertRaises(InvalidReadingError):
                parse_gas_reading(raw)

    def test_valid_water_readings(self) -> None:
        self.assertEqual(parse_water_reading("484", MeterKind.HOT_WATER).text, "484")
        self.assertEqual(parse_water_reading("401.422", MeterKind.COLD_WATER).text, "401.422")
        self.assertEqual(parse_water_reading("401,422", MeterKind.COLD_WATER).text, "401.422")
        self.assertEqual(
            parse_water_reading("123456789", MeterKind.COLD_WATER).value,
            Decimal("123456789"),
        )
        self.assertEqual(parse_water_reading("1234.5678", MeterKind.COLD_WATER).text, "1234.5678")

    def test_invalid_water_readings(self) -> None:
        for raw in ("", "abc", "-1", "-0.5", "1.2.3", "123456.789", "1 2"):
            with self.subTest(raw=raw), self.assertRaises(InvalidReadingError):
                parse_water_reading(raw, MeterKind.COLD_WATER)

    def test_water_decimal_comparison(self) -> None:
        previous = parse_water_reading("401.422", MeterKind.COLD_WATER)
        current = parse_water_reading("398", MeterKind.COLD_WATER)
        self.assertLess(current.value, previous.value)

    def test_electricity_parsing(self) -> None:
        self.assertEqual(parse_reading(MeterKind.ELECTRICITY, "14050").text, "14050")
        self.assertEqual(parse_reading(MeterKind.ELECTRICITY, " 0014050 ").text, "14050")
        self.assertEqual(parse_reading(MeterKind.ELECTRICITY, "0").value, Decimal("0"))
        self.assertEqual(
            parse_reading(MeterKind.ELECTRICITY, "1234567890").value,
            Decimal("1234567890"),
        )

    def test_invalid_electricity_readings(self) -> None:
        for raw in (
            "",
            "abc",
            "-1",
            "1.5",
            "1,5",
            "2 9",
            "12345678901",
        ):
            with self.subTest(raw=raw), self.assertRaises(InvalidReadingError):
                parse_reading(MeterKind.ELECTRICITY, raw)

    def test_water_parser_rejects_non_water_kind(self) -> None:
        with self.assertRaises(ValueError):
            parse_water_reading("1", MeterKind.GAS)


if __name__ == "__main__":
    unittest.main()
