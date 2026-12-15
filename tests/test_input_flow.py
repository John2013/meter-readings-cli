"""Тесты интерактивного ввода показаний."""

from __future__ import annotations

import unittest
from decimal import Decimal

from meter_readings.cli import (
    adjust_decreased_readings,
    resolve_interactive,
)
from meter_readings.models import MeterKind, PreviousReading, ReadingValue, Service


class FakeAsk:
    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"Неожиданный запрос ввода: {prompt!r}")
        return self.answers.pop(0)


def previous(kind: MeterKind, text: str) -> PreviousReading:
    return PreviousReading(kind=kind, value=Decimal(text), text=text)


class InteractiveFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_order_values_with_electricity(self) -> None:
        ask = FakeAsk(["29", "484", "398", "14050"])
        output: list[str] = []

        selected, readings = await resolve_interactive({}, ask=ask, output=output.append)

        self.assertEqual(selected, {Service.GAS, Service.WATER, Service.ELECTRICITY})
        self.assertEqual(readings[MeterKind.GAS].text, "29")
        self.assertEqual(readings[MeterKind.HOT_WATER].text, "484")
        self.assertEqual(readings[MeterKind.COLD_WATER].text, "398")
        self.assertEqual(readings[MeterKind.ELECTRICITY].text, "14050")
        self.assertEqual(len(ask.prompts), 4)
        self.assertTrue(ask.prompts[0].startswith("Газ"))
        self.assertTrue(ask.prompts[1].startswith("Горячая вода"))
        self.assertTrue(ask.prompts[2].startswith("Холодная вода"))
        self.assertTrue(ask.prompts[3].startswith("Электричество"))

    async def test_all_services_skipped(self) -> None:
        ask = FakeAsk(["", "", "", ""])
        output: list[str] = []

        selected, readings = await resolve_interactive({}, ask=ask, output=output.append)

        self.assertEqual(selected, set())
        self.assertEqual(readings, {})
        self.assertEqual(len(ask.prompts), 4)

    async def test_electricity_only_selected(self) -> None:
        ask = FakeAsk(["", "", "", "14050"])
        output: list[str] = []

        selected, readings = await resolve_interactive({}, ask=ask, output=output.append)

        self.assertEqual(selected, {Service.ELECTRICITY})
        self.assertEqual(readings[MeterKind.ELECTRICITY].text, "14050")

    async def test_invalid_value_is_reprompted(self) -> None:
        ask = FakeAsk(["abc", "29", "", "", ""])
        output: list[str] = []

        selected, readings = await resolve_interactive({}, ask=ask, output=output.append)

        self.assertEqual(selected, {Service.GAS})
        self.assertEqual(readings[MeterKind.GAS].text, "29")
        self.assertTrue(any("целым" in line for line in output))
        self.assertEqual(len(ask.prompts), 5)

    async def test_water_missing_reading_is_requested(self) -> None:
        ask = FakeAsk(["", "484", "", "398", ""])
        output: list[str] = []

        selected, readings = await resolve_interactive({}, ask=ask, output=output.append)

        self.assertEqual(selected, {Service.WATER})
        self.assertEqual(readings[MeterKind.HOT_WATER].text, "484")
        self.assertEqual(readings[MeterKind.COLD_WATER].text, "398")
        self.assertIn("пропустить воду целиком", ask.prompts[3])

    async def test_water_incomplete_can_be_skipped_entirely(self) -> None:
        ask = FakeAsk(["", "484", "", "", ""])
        output: list[str] = []

        selected, readings = await resolve_interactive({}, ask=ask, output=output.append)

        self.assertEqual(selected, set())
        self.assertEqual(readings, {})

    async def test_decreased_value_is_replaced_with_previous(self) -> None:
        ask = FakeAsk(["20", "", "", ""])
        output: list[str] = []

        selected, readings = await resolve_interactive(
            {MeterKind.GAS: previous(MeterKind.GAS, "26")},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(selected, {Service.GAS})
        self.assertEqual(readings[MeterKind.GAS].text, "26")
        self.assertTrue(any("меньше предыдущего" in line for line in output))
        self.assertTrue(any("будет передано предыдущее значение" in line for line in output))

    async def test_decreased_water_value_is_replaced_with_previous(self) -> None:
        ask = FakeAsk(["", "484", "398", ""])
        output: list[str] = []

        selected, readings = await resolve_interactive(
            {
                MeterKind.HOT_WATER: previous(MeterKind.HOT_WATER, "482.917"),
                MeterKind.COLD_WATER: previous(MeterKind.COLD_WATER, "401.422"),
            },
            ask=ask,
            output=output.append,
        )

        self.assertEqual(selected, {Service.WATER})
        self.assertEqual(readings[MeterKind.HOT_WATER].text, "484")
        self.assertEqual(readings[MeterKind.COLD_WATER].text, "402")
        self.assertTrue(any("округлённое вверх до целого: 402" in line for line in output))

    async def test_decreased_electricity_value_is_replaced_with_previous(self) -> None:
        ask = FakeAsk(["", "", "", "13900"])
        output: list[str] = []

        selected, readings = await resolve_interactive(
            {MeterKind.ELECTRICITY: previous(MeterKind.ELECTRICITY, "13938")},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(selected, {Service.ELECTRICITY})
        self.assertEqual(readings[MeterKind.ELECTRICITY].text, "13938")
        self.assertTrue(any("меньше предыдущего" in line for line in output))


class ArgumentAdjustmentTests(unittest.TestCase):
    def test_lower_argument_replaced_by_previous(self) -> None:
        output: list[str] = []
        readings = {
            MeterKind.GAS: ReadingValue(MeterKind.GAS, Decimal("20"), "20"),
        }

        selected, adjusted = adjust_decreased_readings(
            {Service.GAS},
            readings,
            {MeterKind.GAS: previous(MeterKind.GAS, "26")},
            output=output.append,
        )

        self.assertEqual(selected, {Service.GAS})
        self.assertEqual(adjusted[MeterKind.GAS].text, "26")
        self.assertTrue(any("будет передано предыдущее значение" in line for line in output))

    def test_water_pair_lower_values_replaced(self) -> None:
        output: list[str] = []
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("480"), "480"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }

        selected, adjusted = adjust_decreased_readings(
            {Service.WATER},
            readings,
            {
                MeterKind.HOT_WATER: previous(MeterKind.HOT_WATER, "482.917"),
                MeterKind.COLD_WATER: previous(MeterKind.COLD_WATER, "401.422"),
            },
            output=output.append,
        )

        self.assertEqual(selected, {Service.WATER})
        self.assertEqual(adjusted[MeterKind.HOT_WATER].text, "483")
        self.assertEqual(adjusted[MeterKind.COLD_WATER].text, "402")
        self.assertEqual(len(output), 2)

    def test_lower_electricity_argument_replaced_by_previous(self) -> None:
        output: list[str] = []
        readings = {
            MeterKind.ELECTRICITY: ReadingValue(MeterKind.ELECTRICITY, Decimal("13900"), "13900"),
        }

        selected, adjusted = adjust_decreased_readings(
            {Service.ELECTRICITY},
            readings,
            {MeterKind.ELECTRICITY: previous(MeterKind.ELECTRICITY, "13938")},
            output=output.append,
        )

        self.assertEqual(selected, {Service.ELECTRICITY})
        self.assertEqual(adjusted[MeterKind.ELECTRICITY].text, "13938")
        self.assertTrue(any("будет передано предыдущее значение" in line for line in output))

    def test_higher_argument_is_unchanged(self) -> None:
        output: list[str] = []
        readings = {
            MeterKind.GAS: ReadingValue(MeterKind.GAS, Decimal("29"), "29"),
        }

        _, adjusted = adjust_decreased_readings(
            {Service.GAS},
            readings,
            {MeterKind.GAS: previous(MeterKind.GAS, "26")},
            output=output.append,
        )

        self.assertEqual(adjusted[MeterKind.GAS].text, "29")
        self.assertEqual(output, [])


if __name__ == "__main__":
    unittest.main()
