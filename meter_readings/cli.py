"""CLI-сценарий передачи показаний."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum
from pathlib import Path

from meter_readings.config import DEFAULT_CONFIG_PATH, Config, ConfigError, load_config
from meter_readings.http import AsyncHttpClient
from meter_readings.models import (
    InvalidReadingError,
    MeterKind,
    PreviousReading,
    ReadingValue,
    Service,
    SubmitResult,
    SubmitStatus,
    meter_label,
    parse_reading,
    service_label,
)
from meter_readings.providers.base import CaptchaPrompt, Provider
from meter_readings.providers.electricity import ELECTRICITY_BASE_URL, ElectricityProvider
from meter_readings.providers.gas import GAS_BASE_URL, GasProvider
from meter_readings.providers.water import (
    WATER_BASE_URL,
    WaterProvider,
    create_auto_captcha_prompt,
    create_captcha_prompt,
)

AsyncAsk = Callable[[str], Awaitable[str]]
Output = Callable[[str], None]

SERVICE_ORDER = (Service.GAS, Service.WATER, Service.ELECTRICITY)
STATUS_LABELS = {
    SubmitStatus.SUCCESS: "успешно",
    SubmitStatus.ERROR: "ошибка",
}


class ArgumentError(Exception):
    """Ошибка аргументов командной строки."""


class RunMode(StrEnum):
    ARGS = "args"
    INTERACTIVE = "interactive"


@dataclass
class CliOptions:
    mode: RunMode
    selected_services: set[Service] = field(default_factory=set)
    readings: dict[MeterKind, ReadingValue] = field(default_factory=dict)
    yes: bool = False
    auto_captcha: bool = True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meter-readings",
        description=(
            "Передача показаний газа, горячей и холодной воды, а также электроэнергии "
            "через локальный CLI."
        ),
    )
    parser.add_argument(
        "-g",
        "--gas",
        metavar="ПОКАЗАНИЕ",
        help="Показание газа (целое неотрицательное число).",
    )
    parser.add_argument(
        "-H",
        "--hot-water",
        dest="hot_water",
        metavar="ПОКАЗАНИЕ",
        help="Показание горячей воды.",
    )
    parser.add_argument(
        "-c",
        "--cold-water",
        dest="cold_water",
        metavar="ПОКАЗАНИЕ",
        help="Показание холодной воды.",
    )
    parser.add_argument(
        "-e",
        "--electricity",
        metavar="ПОКАЗАНИЕ",
        help="Показание электроэнергии (целое число до 10 цифр).",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Не запрашивать подтверждение сводки перед отправкой.",
    )
    parser.add_argument(
        "--no-auto-captcha",
        action="store_true",
        help="Не распознавать капчу воды автоматически и всегда запрашивать код вручную.",
    )
    return parser


def parse_cli_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def _optional_arg(args: argparse.Namespace, name: str) -> str | None:
    value = getattr(args, name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ArgumentError(f"Аргумент --{name.replace('_', '-')} должен быть строкой.")
    return value


def _parse_argument(kind: MeterKind, raw: str, flag: str) -> ReadingValue:
    try:
        return parse_reading(kind, raw)
    except InvalidReadingError as exc:
        raise ArgumentError(f"Некорректное значение {flag}: {exc}") from exc


def build_options(args: argparse.Namespace) -> CliOptions:
    gas_raw = _optional_arg(args, "gas")
    hot_raw = _optional_arg(args, "hot_water")
    cold_raw = _optional_arg(args, "cold_water")
    electricity_raw = _optional_arg(args, "electricity")
    yes = bool(getattr(args, "yes", False))
    auto_captcha = not bool(getattr(args, "no_auto_captcha", False))

    has_any_reading = any(
        value is not None for value in (gas_raw, hot_raw, cold_raw, electricity_raw)
    )
    if not has_any_reading:
        return CliOptions(mode=RunMode.INTERACTIVE, yes=yes, auto_captcha=auto_captcha)

    readings: dict[MeterKind, ReadingValue] = {}
    selected: set[Service] = set()

    if gas_raw is not None:
        readings[MeterKind.GAS] = _parse_argument(MeterKind.GAS, gas_raw, "-g/--gas")
        selected.add(Service.GAS)

    if (hot_raw is None) != (cold_raw is None):
        raise ArgumentError(
            "Для воды нужно указать оба показания: -H/--hot-water и -c/--cold-water."
        )
    if hot_raw is not None and cold_raw is not None:
        readings[MeterKind.HOT_WATER] = _parse_argument(
            MeterKind.HOT_WATER, hot_raw, "-H/--hot-water"
        )
        readings[MeterKind.COLD_WATER] = _parse_argument(
            MeterKind.COLD_WATER, cold_raw, "-c/--cold-water"
        )
        selected.add(Service.WATER)

    if electricity_raw is not None:
        readings[MeterKind.ELECTRICITY] = _parse_argument(
            MeterKind.ELECTRICITY, electricity_raw, "-e/--electricity"
        )
        selected.add(Service.ELECTRICITY)

    return CliOptions(
        mode=RunMode.ARGS,
        selected_services=selected,
        readings=readings,
        yes=yes,
        auto_captcha=auto_captcha,
    )


def make_terminal_ask(input_func: Callable[[str], str] = input) -> AsyncAsk:
    async def ask(prompt: str) -> str:
        return (await asyncio.to_thread(input_func, prompt)).strip()

    return ask


def apply_previous_rule(
    kind: MeterKind,
    reading: ReadingValue,
    previous: PreviousReading | None,
    *,
    output: Output,
) -> ReadingValue:
    if previous is None or reading.value >= previous.value:
        return reading
    adjusted_number = int(previous.value.to_integral_value(rounding=ROUND_CEILING))
    output(
        f"Внимание: показание «{meter_label(kind)}» ({reading.text}) "
        f"меньше предыдущего ({previous.text}) — будет передано предыдущее значение, "
        f"округлённое вверх до целого: {adjusted_number}."
    )
    return ReadingValue(
        kind=kind,
        value=Decimal(adjusted_number),
        text=str(adjusted_number),
    )


async def prompt_reading(
    kind: MeterKind,
    previous: PreviousReading | None,
    *,
    ask: AsyncAsk,
    output: Output,
    empty_skips_water: bool = False,
) -> ReadingValue | None:
    while True:
        previous_hint = f" (предыдущее: {previous.text})" if previous is not None else ""
        skip_hint = " (пусто — пропустить воду целиком)" if empty_skips_water else ""
        raw = (await ask(f"{meter_label(kind)}{previous_hint}{skip_hint}: ")).strip()
        if raw == "":
            return None
        try:
            reading = parse_reading(kind, raw)
        except InvalidReadingError as exc:
            output(str(exc))
            continue
        return apply_previous_rule(kind, reading, previous, output=output)


async def prompt_water(
    previous: dict[MeterKind, PreviousReading],
    *,
    ask: AsyncAsk,
    output: Output,
) -> dict[MeterKind, ReadingValue]:
    hot = await prompt_reading(
        MeterKind.HOT_WATER, previous.get(MeterKind.HOT_WATER), ask=ask, output=output
    )
    cold = await prompt_reading(
        MeterKind.COLD_WATER, previous.get(MeterKind.COLD_WATER), ask=ask, output=output
    )
    if hot is None and cold is None:
        return {}

    if hot is None:
        hot = await prompt_reading(
            MeterKind.HOT_WATER,
            previous.get(MeterKind.HOT_WATER),
            ask=ask,
            output=output,
            empty_skips_water=True,
        )
        if hot is None:
            return {}
    elif cold is None:
        cold = await prompt_reading(
            MeterKind.COLD_WATER,
            previous.get(MeterKind.COLD_WATER),
            ask=ask,
            output=output,
            empty_skips_water=True,
        )
        if cold is None:
            return {}

    assert hot is not None and cold is not None
    return {MeterKind.HOT_WATER: hot, MeterKind.COLD_WATER: cold}


async def resolve_interactive(
    previous: dict[MeterKind, PreviousReading],
    *,
    ask: AsyncAsk,
    output: Output,
) -> tuple[set[Service], dict[MeterKind, ReadingValue]]:
    selected: set[Service] = set()
    readings: dict[MeterKind, ReadingValue] = {}

    gas = await prompt_reading(MeterKind.GAS, previous.get(MeterKind.GAS), ask=ask, output=output)
    if gas is not None:
        readings[MeterKind.GAS] = gas
        selected.add(Service.GAS)

    water = await prompt_water(previous, ask=ask, output=output)
    if water:
        readings.update(water)
        selected.add(Service.WATER)

    electricity = await prompt_reading(
        MeterKind.ELECTRICITY,
        previous.get(MeterKind.ELECTRICITY),
        ask=ask,
        output=output,
    )
    if electricity is not None:
        readings[MeterKind.ELECTRICITY] = electricity
        selected.add(Service.ELECTRICITY)
    return selected, readings


def adjust_decreased_readings(
    selected: set[Service],
    readings: dict[MeterKind, ReadingValue],
    previous: dict[MeterKind, PreviousReading],
    *,
    output: Output,
) -> tuple[set[Service], dict[MeterKind, ReadingValue]]:
    adjusted = dict(readings)
    for kind in (
        MeterKind.GAS,
        MeterKind.HOT_WATER,
        MeterKind.COLD_WATER,
        MeterKind.ELECTRICITY,
    ):
        current = adjusted.get(kind)
        if current is None:
            continue
        adjusted[kind] = apply_previous_rule(kind, current, previous.get(kind), output=output)
    return set(selected), adjusted


async def fetch_previous(
    providers: Mapping[Service, Provider],
    services: set[Service],
    *,
    output: Output,
) -> dict[MeterKind, PreviousReading]:
    selected = [
        service for service in SERVICE_ORDER if service in services and service in providers
    ]
    if not selected:
        return {}
    results = await asyncio.gather(
        *(providers[service].fetch_last() for service in selected),
        return_exceptions=True,
    )
    previous: dict[MeterKind, PreviousReading] = {}
    for service, result in zip(selected, results, strict=True):
        if isinstance(result, BaseException):
            output(
                f"Не удалось получить предыдущие показания "
                f"({service_label(service).lower()}): {result}. Ввод продолжится."
            )
        else:
            previous.update(result)
    return previous


async def _submit_one(
    provider: Provider,
    readings: Mapping[MeterKind, ReadingValue],
) -> SubmitResult:
    try:
        return await provider.submit(readings)
    except Exception as exc:
        return SubmitResult(
            service=provider.service,
            status=SubmitStatus.ERROR,
            message=f"Непредвиденная ошибка: {exc}",
        )


async def submit_selected(
    providers: Mapping[Service, Provider],
    selected: set[Service],
    readings: Mapping[MeterKind, ReadingValue],
) -> dict[Service, SubmitResult]:
    services = [
        service for service in SERVICE_ORDER if service in selected and service in providers
    ]
    if not services:
        return {}
    results = await asyncio.gather(
        *(_submit_one(providers[service], readings) for service in services)
    )
    return {result.service: result for result in results}


def _previous_hint(kind: MeterKind, previous: Mapping[MeterKind, PreviousReading]) -> str:
    previous_reading = previous.get(kind)
    if previous_reading is None:
        return ""
    return f" (предыдущее: {previous_reading.text})"


def print_summary(
    selected: set[Service],
    readings: Mapping[MeterKind, ReadingValue],
    previous: Mapping[MeterKind, PreviousReading],
    *,
    output: Output,
) -> None:
    output("Сводка показаний:")
    for service in SERVICE_ORDER:
        if service not in selected:
            continue
        if service is Service.GAS:
            gas = readings.get(MeterKind.GAS)
            if gas is not None:
                output(f"  Газ: {gas.text}{_previous_hint(MeterKind.GAS, previous)}")
        elif service is Service.WATER:
            hot = readings.get(MeterKind.HOT_WATER)
            cold = readings.get(MeterKind.COLD_WATER)
            if hot is not None:
                output(f"  Горячая вода: {hot.text}{_previous_hint(MeterKind.HOT_WATER, previous)}")
            if cold is not None:
                output(
                    f"  Холодная вода: {cold.text}{_previous_hint(MeterKind.COLD_WATER, previous)}"
                )
        elif service is Service.ELECTRICITY:
            electricity = readings.get(MeterKind.ELECTRICITY)
            if electricity is not None:
                output(
                    f"  Электричество: {electricity.text}"
                    f"{_previous_hint(MeterKind.ELECTRICITY, previous)}"
                )


def format_result(result: SubmitResult) -> str:
    status_label = STATUS_LABELS[result.status]
    return f"{service_label(result.service)}: {status_label} — {result.message}"


def _is_yes(answer: str) -> bool:
    return answer.strip().lower() in {"y", "yes", "д", "да"}


async def run_cli(
    options: CliOptions,
    providers: Mapping[Service, Provider],
    *,
    ask: AsyncAsk,
    output: Output,
) -> int:
    selected = set(options.selected_services)
    readings = dict(options.readings)

    fetch_services = (
        set(selected)
        if options.mode is RunMode.ARGS
        else {Service.GAS, Service.WATER, Service.ELECTRICITY}
    )

    previous = await fetch_previous(providers, fetch_services, output=output)

    if options.mode is RunMode.INTERACTIVE:
        selected, readings = await resolve_interactive(previous, ask=ask, output=output)
        if not selected:
            output("Показания не введены — отправка отменена.")
            return 0
    else:
        selected, readings = adjust_decreased_readings(selected, readings, previous, output=output)

    print_summary(selected, readings, previous, output=output)
    if not options.yes:
        answer = await ask("Отправить показания? [y/N]: ")
        if not _is_yes(answer):
            output("Отправка отменена.")
            return 0

    results = await submit_selected(providers, selected, readings)
    for service in SERVICE_ORDER:
        result = results.get(service)
        if result is not None:
            output(format_result(result))

    failed = {service for service, result in results.items() if result.status is SubmitStatus.ERROR}
    while failed:
        answer = await ask("Повторить неудачные услуги? [y/N]: ")
        if not _is_yes(answer):
            break
        retried = await submit_selected(providers, failed, readings)
        for service in SERVICE_ORDER:
            result = retried.get(service)
            if result is not None:
                results[service] = result
                output(format_result(result))
        failed = {
            service for service, result in results.items() if result.status is SubmitStatus.ERROR
        }

    if any(result.status is SubmitStatus.ERROR for result in results.values()):
        return 1
    return 0


def create_provider_set(
    config: Config,
    *,
    captcha_prompt: CaptchaPrompt | None = None,
) -> tuple[dict[Service, Provider], list[AsyncHttpClient]]:
    gas_client = AsyncHttpClient(GAS_BASE_URL)
    water_client = AsyncHttpClient(WATER_BASE_URL)
    electricity_client = AsyncHttpClient(ELECTRICITY_BASE_URL)
    prompt = captcha_prompt or create_auto_captcha_prompt()
    providers: dict[Service, Provider] = {
        Service.GAS: GasProvider(config.gas_account, gas_client),
        Service.WATER: WaterProvider(
            config.water_account,
            config.flat,
            water_client,
            captcha_prompt=prompt,
        ),
        Service.ELECTRICITY: ElectricityProvider(
            config.electricity_account,
            config.flat,
            electricity_client,
        ),
    }
    return providers, [gas_client, water_client, electricity_client]


async def _async_main(
    options: CliOptions,
    config: Config,
    *,
    input_func: Callable[[str], str],
    output: Output,
) -> int:
    ask = make_terminal_ask(input_func)
    manual_captcha_prompt = create_captcha_prompt(input_fn=input_func, output=output)
    captcha_prompt = (
        create_auto_captcha_prompt(manual_prompt=manual_captcha_prompt, output=output)
        if options.auto_captcha
        else manual_captcha_prompt
    )
    providers, clients = create_provider_set(config, captcha_prompt=captcha_prompt)
    try:
        return await run_cli(options, providers, ask=ask, output=output)
    finally:
        for client in clients:
            await client.aclose()


def main(
    argv: Sequence[str] | None = None,
    *,
    config_path: Path | str = DEFAULT_CONFIG_PATH,
    input_func: Callable[[str], str] = input,
    output: Output = print,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        options = build_options(args)
    except ArgumentError as exc:
        print(f"Ошибка аргументов: {exc}", file=sys.stderr)
        return 2
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 1
    try:
        return asyncio.run(
            _async_main(
                options,
                config,
                input_func=input_func,
                output=output,
            )
        )
    except KeyboardInterrupt:
        print("Прервано пользователем.", file=sys.stderr)
        return 1
