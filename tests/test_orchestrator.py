"""Тесты оркестратора CLI и конкурентной отправки."""

from __future__ import annotations

import asyncio
import contextlib
import io
import tempfile
import unittest
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from unittest import mock

from meter_readings import cli as cli_module
from meter_readings.cli import (
    build_options,
    create_provider_set,
    fetch_previous,
    main,
    parse_cli_args,
    run_cli,
)
from meter_readings.models import (
    MeterKind,
    PreviousReading,
    ProviderError,
    ReadingValue,
    Service,
    SubmitResult,
    SubmitStatus,
)
from meter_readings.providers.electricity import ElectricityProvider
from meter_readings.providers.gas import GasProvider
from meter_readings.providers.water import WaterProvider
from tests.config_fixture import CONFIG


class FakeAsk:
    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.answers:
            raise AssertionError(f"Неожиданный запрос ввода: {prompt!r}")
        return self.answers.pop(0)


def options_for(argv: list[str]):
    return build_options(parse_cli_args(argv))


def previous(kind: MeterKind, text: str) -> PreviousReading:
    return PreviousReading(kind=kind, value=Decimal(text), text=text)


class FakeProvider:
    def __init__(
        self,
        service: Service,
        *,
        last: dict[MeterKind, PreviousReading] | None = None,
        results: list[SubmitResult] | None = None,
    ) -> None:
        self.service = service
        self.last = last or {}
        self.results = (
            list(results)
            if results is not None
            else [SubmitResult(service, SubmitStatus.SUCCESS, "готово")]
        )
        self.fetch_calls = 0
        self.submit_calls: list[dict[MeterKind, ReadingValue]] = []

    async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
        self.fetch_calls += 1
        return dict(self.last)

    async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
        self.submit_calls.append(dict(readings))
        if len(self.results) > 1:
            return self.results.pop(0)
        return self.results[0]


class BarrierProvider:
    def __init__(
        self,
        service: Service,
        my_event: asyncio.Event,
        other_event: asyncio.Event,
        readings: dict[MeterKind, PreviousReading],
    ) -> None:
        self.service = service
        self._my_event = my_event
        self._other_event = other_event
        self._readings = readings

    async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
        self._my_event.set()
        await asyncio.wait_for(self._other_event.wait(), timeout=0.5)
        return dict(self._readings)

    async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
        return SubmitResult(self.service, SubmitStatus.SUCCESS, "ок")


class OrchestratorTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_previous_is_concurrent(self) -> None:
        gas_started = asyncio.Event()
        water_started = asyncio.Event()
        gas = BarrierProvider(
            Service.GAS,
            gas_started,
            water_started,
            {MeterKind.GAS: previous(MeterKind.GAS, "26")},
        )
        water = BarrierProvider(
            Service.WATER,
            water_started,
            gas_started,
            {
                MeterKind.HOT_WATER: previous(MeterKind.HOT_WATER, "482.917"),
                MeterKind.COLD_WATER: previous(MeterKind.COLD_WATER, "401.422"),
            },
        )
        output: list[str] = []

        result = await fetch_previous(
            {Service.GAS: gas, Service.WATER: water},
            {Service.GAS, Service.WATER},
            output=output.append,
        )

        self.assertTrue(gas_started.is_set())
        self.assertTrue(water_started.is_set())
        self.assertEqual(
            set(result),
            {MeterKind.GAS, MeterKind.HOT_WATER, MeterKind.COLD_WATER},
        )
        self.assertEqual(output, [])

    async def test_args_mode_prefetches_and_submits_only_selected(self) -> None:
        gas = FakeProvider(Service.GAS)
        water = FakeProvider(Service.WATER)
        electricity = FakeProvider(Service.ELECTRICITY)
        ask = FakeAsk(["y"])
        output: list[str] = []

        code = await run_cli(
            options_for(["-g", "29"]),
            {
                Service.GAS: gas,
                Service.WATER: water,
                Service.ELECTRICITY: electricity,
            },
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(gas.fetch_calls, 1)
        self.assertEqual(water.fetch_calls, 0)
        self.assertEqual(electricity.fetch_calls, 0)
        self.assertEqual(len(gas.submit_calls), 1)
        self.assertEqual(water.submit_calls, [])
        self.assertEqual(electricity.submit_calls, [])
        self.assertTrue(any("Газ: успешно" in line for line in output))

    async def test_cancel_summary_sends_nothing(self) -> None:
        gas = FakeProvider(Service.GAS)
        ask = FakeAsk(["n"])
        output: list[str] = []

        code = await run_cli(
            options_for(["-g", "29"]),
            {Service.GAS: gas},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(gas.submit_calls, [])
        self.assertTrue(any("Отправка отменена" in line for line in output))

    async def test_yes_skips_summary_and_adjusts_decreased_reading(self) -> None:
        gas = FakeProvider(
            Service.GAS,
            last={MeterKind.GAS: previous(MeterKind.GAS, "26")},
        )
        ask = FakeAsk([])
        output: list[str] = []

        code = await run_cli(
            options_for(["-g", "20", "--yes"]),
            {Service.GAS: gas},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(gas.submit_calls), 1)
        self.assertEqual(gas.submit_calls[0][MeterKind.GAS].text, "26")
        self.assertEqual(ask.prompts, [])
        self.assertTrue(any("меньше предыдущего" in line for line in output))
        self.assertTrue(any("Сводка показаний" in line for line in output))

    async def test_partial_failure_retries_only_failed_service(self) -> None:
        gas = FakeProvider(
            Service.GAS,
            results=[
                SubmitResult(Service.GAS, SubmitStatus.ERROR, "сбой газа"),
                SubmitResult(Service.GAS, SubmitStatus.SUCCESS, "газ готов"),
            ],
        )
        water = FakeProvider(
            Service.WATER,
            results=[SubmitResult(Service.WATER, SubmitStatus.SUCCESS, "вода ок")],
        )
        ask = FakeAsk(["y", "y"])
        output: list[str] = []

        code = await run_cli(
            options_for(["-g", "29", "-H", "484", "-c", "398"]),
            {Service.GAS: gas, Service.WATER: water},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(gas.submit_calls), 2)
        self.assertEqual(len(water.submit_calls), 1)
        self.assertTrue(any("сбой газа" in line for line in output))
        self.assertTrue(any("газ готов" in line for line in output))

    async def test_declined_retry_returns_error_code(self) -> None:
        gas = FakeProvider(
            Service.GAS,
            results=[SubmitResult(Service.GAS, SubmitStatus.ERROR, "сбой газа")],
        )
        water = FakeProvider(
            Service.WATER,
            results=[SubmitResult(Service.WATER, SubmitStatus.SUCCESS, "вода ок")],
        )
        ask = FakeAsk(["y", "n"])

        code = await run_cli(
            options_for(["-g", "29", "-H", "484", "-c", "398"]),
            {Service.GAS: gas, Service.WATER: water},
            ask=ask,
            output=lambda line: None,
        )

        self.assertEqual(code, 1)
        self.assertEqual(len(gas.submit_calls), 1)
        self.assertEqual(len(water.submit_calls), 1)

    async def test_args_mode_adjusts_decreased_electricity(self) -> None:
        electricity = FakeProvider(
            Service.ELECTRICITY,
            last={MeterKind.ELECTRICITY: previous(MeterKind.ELECTRICITY, "13938")},
        )
        ask = FakeAsk([])
        output: list[str] = []

        code = await run_cli(
            options_for(["-e", "13900", "--yes"]),
            {Service.ELECTRICITY: electricity},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(electricity.submit_calls[0][MeterKind.ELECTRICITY].text, "13938")
        self.assertTrue(any("меньше предыдущего" in line for line in output))

    async def test_electricity_only_submits_electricity(self) -> None:
        electricity = FakeProvider(Service.ELECTRICITY)
        ask = FakeAsk([])
        output: list[str] = []

        code = await run_cli(
            options_for(["-e", "14050", "--yes"]),
            {Service.ELECTRICITY: electricity},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(electricity.fetch_calls, 1)
        self.assertEqual(len(electricity.submit_calls), 1)
        self.assertEqual(electricity.submit_calls[0][MeterKind.ELECTRICITY].text, "14050")
        self.assertTrue(any("Электричество: успешно" in line for line in output))

    async def test_gas_submit_is_not_blocked_by_water_captcha_wait(self) -> None:
        water_started = asyncio.Event()
        water_release = asyncio.Event()
        gas_done = asyncio.Event()

        class WaterProviderStub:
            service = Service.WATER

            async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
                return {}

            async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
                water_started.set()
                await asyncio.wait_for(water_release.wait(), timeout=1.0)
                return SubmitResult(Service.WATER, SubmitStatus.SUCCESS, "вода ок")

        class GasProviderStub:
            service = Service.GAS

            async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
                return {}

            async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
                await asyncio.wait_for(water_started.wait(), timeout=1.0)
                gas_done.set()
                return SubmitResult(Service.GAS, SubmitStatus.SUCCESS, "газ ок")

        water = WaterProviderStub()
        gas = GasProviderStub()
        task = asyncio.create_task(
            run_cli(
                options_for(["-g", "29", "-H", "484", "-c", "398", "--yes"]),
                {Service.GAS: gas, Service.WATER: water},
                ask=FakeAsk([]),
                output=lambda line: None,
            )
        )
        try:
            await asyncio.wait_for(gas_done.wait(), timeout=0.5)
            self.assertTrue(water_started.is_set())
        finally:
            water_release.set()
        code = await asyncio.wait_for(task, timeout=0.5)

        self.assertEqual(code, 0)

    async def test_interactive_full_flow(self) -> None:
        gas = FakeProvider(
            Service.GAS,
            last={MeterKind.GAS: previous(MeterKind.GAS, "26")},
        )
        water = FakeProvider(
            Service.WATER,
            last={
                MeterKind.HOT_WATER: previous(MeterKind.HOT_WATER, "482.917"),
                MeterKind.COLD_WATER: previous(MeterKind.COLD_WATER, "401.422"),
            },
        )
        electricity = FakeProvider(
            Service.ELECTRICITY,
            last={MeterKind.ELECTRICITY: previous(MeterKind.ELECTRICITY, "13938")},
        )
        ask = FakeAsk(["29", "484", "398", "14050", "y"])
        output: list[str] = []

        code = await run_cli(
            options_for([]),
            {
                Service.GAS: gas,
                Service.WATER: water,
                Service.ELECTRICITY: electricity,
            },
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(gas.submit_calls), 1)
        self.assertEqual(len(water.submit_calls), 1)
        self.assertEqual(
            water.submit_calls[0][MeterKind.COLD_WATER].text,
            "402",
        )
        self.assertEqual(len(electricity.submit_calls), 1)
        self.assertEqual(electricity.submit_calls[0][MeterKind.ELECTRICITY].text, "14050")
        self.assertIn("предыдущее: 13938", ask.prompts[3])
        self.assertTrue(any("Сводка показаний" in line for line in output))
        self.assertTrue(any("Электричество: 14050 (предыдущее: 13938)" in line for line in output))

    async def test_fetch_error_does_not_block_interactive_flow(self) -> None:
        class FailingGasProvider:
            service = Service.GAS

            async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
                raise ProviderError("нет связи")

            async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
                return SubmitResult(Service.GAS, SubmitStatus.SUCCESS, "газ ок")

        gas = FailingGasProvider()
        water = FakeProvider(
            Service.WATER,
            last={
                MeterKind.HOT_WATER: previous(MeterKind.HOT_WATER, "482.917"),
                MeterKind.COLD_WATER: previous(MeterKind.COLD_WATER, "390"),
            },
        )
        ask = FakeAsk(["29", "484", "398", "", "y"])
        output: list[str] = []

        code = await run_cli(
            options_for([]),
            {Service.GAS: gas, Service.WATER: water},
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertTrue(any("Не удалось получить предыдущие показания" in line for line in output))
        self.assertTrue(any("Газ: успешно" in line for line in output))

    async def test_electricity_fetch_error_does_not_block_interactive_flow(self) -> None:
        class FailingElectricityProvider:
            service = Service.ELECTRICITY

            def __init__(self) -> None:
                self.submit_calls: list[dict[MeterKind, ReadingValue]] = []

            async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
                raise ProviderError("нет связи")

            async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
                self.submit_calls.append(dict(readings))
                return SubmitResult(Service.ELECTRICITY, SubmitStatus.SUCCESS, "электро ок")

        gas = FakeProvider(Service.GAS)
        water = FakeProvider(Service.WATER)
        electricity = FailingElectricityProvider()
        ask = FakeAsk(["", "", "", "14050", "y"])
        output: list[str] = []

        code = await run_cli(
            options_for([]),
            {
                Service.GAS: gas,
                Service.WATER: water,
                Service.ELECTRICITY: electricity,
            },
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertTrue(
            any(
                "Не удалось получить предыдущие показания" in line and "электричество" in line
                for line in output
            )
        )
        self.assertEqual(len(electricity.submit_calls), 1)
        self.assertTrue(any("Электричество: успешно" in line for line in output))

    async def test_interactive_all_skipped(self) -> None:
        gas = FakeProvider(Service.GAS)
        water = FakeProvider(Service.WATER)
        electricity = FakeProvider(Service.ELECTRICITY)
        ask = FakeAsk(["", "", "", ""])
        output: list[str] = []

        code = await run_cli(
            options_for([]),
            {
                Service.GAS: gas,
                Service.WATER: water,
                Service.ELECTRICITY: electricity,
            },
            ask=ask,
            output=output.append,
        )

        self.assertEqual(code, 0)
        self.assertEqual(gas.submit_calls, [])
        self.assertEqual(water.submit_calls, [])
        self.assertEqual(electricity.submit_calls, [])
        self.assertTrue(any("Показания не введены" in line for line in output))


class ProviderSetTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_provider_set_includes_electricity_and_three_clients(self) -> None:
        providers, clients = create_provider_set(CONFIG)
        try:
            self.assertEqual(set(providers), {Service.GAS, Service.WATER, Service.ELECTRICITY})
            self.assertIsInstance(providers[Service.GAS], GasProvider)
            self.assertIsInstance(providers[Service.WATER], WaterProvider)
            self.assertIsInstance(providers[Service.ELECTRICITY], ElectricityProvider)
            self.assertEqual(len(clients), 3)
        finally:
            for client in clients:
                await client.aclose()


class CaptchaWiringTests(unittest.IsolatedAsyncioTestCase):
    async def _prompt_for(
        self, argv: list[str]
    ) -> tuple[object | None, int, list[object], object, object]:
        options = build_options(parse_cli_args(argv))
        captured: dict[str, object] = {}
        manual_calls = 0
        auto_calls: list[object] = []
        manual_prompt = object()
        auto_prompt = object()

        def fake_create_manual(**_kwargs: object) -> object:
            nonlocal manual_calls
            manual_calls += 1
            return manual_prompt

        def fake_create_auto(**kwargs: object) -> object:
            auto_calls.append(kwargs.get("manual_prompt"))
            return auto_prompt

        def fake_provider_set(config: object, *, captcha_prompt: object = None) -> object:
            captured["prompt"] = captcha_prompt
            return {}, []

        async def fake_run(
            options_arg: object, providers: object, *, ask: object, output: object
        ) -> int:
            return 0

        with (
            mock.patch.object(cli_module, "create_captcha_prompt", side_effect=fake_create_manual),
            mock.patch.object(
                cli_module, "create_auto_captcha_prompt", side_effect=fake_create_auto
            ),
            mock.patch.object(cli_module, "create_provider_set", side_effect=fake_provider_set),
            mock.patch.object(cli_module, "run_cli", new=fake_run),
        ):
            await cli_module._async_main(
                options,
                CONFIG,
                input_func=lambda _: "",
                output=lambda _: None,
            )
        return captured["prompt"], manual_calls, auto_calls, manual_prompt, auto_prompt

    async def test_default_uses_auto_prompt(self) -> None:
        prompt, manual_calls, auto_calls, manual_prompt, auto_prompt = await self._prompt_for([])

        self.assertEqual(manual_calls, 1)
        self.assertEqual(auto_calls, [manual_prompt])
        self.assertIs(prompt, auto_prompt)

    async def test_no_auto_captcha_uses_manual_prompt_only(self) -> None:
        prompt, manual_calls, auto_calls, manual_prompt, _auto_prompt = await self._prompt_for(
            ["--no-auto-captcha"]
        )

        self.assertEqual(manual_calls, 1)
        self.assertEqual(auto_calls, [])
        self.assertIs(prompt, manual_prompt)


class MainEntryTests(unittest.TestCase):
    def test_missing_config_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "config.toml"
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
                code = main([], config_path=missing)

        self.assertEqual(code, 1)
        self.assertIn("Ошибка конфигурации", stderr.getvalue())

    def test_invalid_arguments_return_code_2_before_config(self) -> None:
        stderr = io.StringIO()
        with (
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = main(["-g", "abc"], config_path="does-not-exist.toml")

        self.assertEqual(code, 2)
        self.assertIn("Ошибка аргументов", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
