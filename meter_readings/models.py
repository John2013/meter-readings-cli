"""Модели данных и проверка показаний."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum

GAS_RE = re.compile(r"\d+")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
ELECTRICITY_MAX_DIGITS = 10


class Service(StrEnum):
    GAS = "gas"
    WATER = "water"
    ELECTRICITY = "electricity"


class MeterKind(StrEnum):
    GAS = "gas"
    HOT_WATER = "hot_water"
    COLD_WATER = "cold_water"
    ELECTRICITY = "electricity"


class SubmitStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"


SERVICE_LABELS = {
    Service.GAS: "Газ",
    Service.WATER: "Вода",
    Service.ELECTRICITY: "Электричество",
}

METER_LABELS = {
    MeterKind.GAS: "Газ",
    MeterKind.HOT_WATER: "Горячая вода",
    MeterKind.COLD_WATER: "Холодная вода",
    MeterKind.ELECTRICITY: "Электричество",
}


class InvalidReadingError(ValueError):
    """Некорректный формат показания."""


class ProviderError(Exception):
    """Ошибка взаимодействия с сервисом передачи показаний."""


@dataclass(frozen=True)
class ReadingValue:
    kind: MeterKind
    value: Decimal
    text: str


@dataclass(frozen=True)
class PreviousReading:
    kind: MeterKind
    value: Decimal
    text: str


@dataclass(frozen=True)
class SubmitResult:
    service: Service
    status: SubmitStatus
    message: str


def service_label(service: Service) -> str:
    return SERVICE_LABELS[service]


def meter_label(kind: MeterKind) -> str:
    return METER_LABELS[kind]


def parse_reading(kind: MeterKind, raw: str) -> ReadingValue:
    text = raw.strip()
    if kind is MeterKind.GAS:
        if not GAS_RE.fullmatch(text):
            raise InvalidReadingError("Показание газа должно быть целым неотрицательным числом.")
        number = int(text)
        return ReadingValue(kind=kind, value=Decimal(number), text=str(number))

    if kind is MeterKind.ELECTRICITY:
        if not GAS_RE.fullmatch(text):
            raise InvalidReadingError(
                "Показание электроэнергии должно быть целым неотрицательным числом."
            )
        if len(text) > ELECTRICITY_MAX_DIGITS:
            raise InvalidReadingError(
                f"Показание электроэнергии должно быть не длиннее {ELECTRICITY_MAX_DIGITS} цифр."
            )
        number = int(text)
        return ReadingValue(kind=kind, value=Decimal(number), text=str(number))

    label = "Показание воды"

    normalized = text.replace(",", ".")
    if not NUMBER_RE.fullmatch(normalized):
        raise InvalidReadingError(
            f"{label} должно быть неотрицательным числом (целым или дробным, "
            "разделитель — точка или запятая)."
        )
    if len(normalized) > 9:
        raise InvalidReadingError(f"{label} должно быть не длиннее 9 символов (включая точку).")
    try:
        value = Decimal(normalized)
    except InvalidOperation as exc:
        raise InvalidReadingError(f"{label} содержит некорректное число.") from exc
    return ReadingValue(kind=kind, value=value, text=normalized)


def parse_gas_reading(raw: str) -> ReadingValue:
    return parse_reading(MeterKind.GAS, raw)


def parse_water_reading(raw: str, kind: MeterKind) -> ReadingValue:
    if kind not in (MeterKind.HOT_WATER, MeterKind.COLD_WATER):
        raise ValueError("Ожидалось показание горячей или холодной воды.")
    return parse_reading(kind, raw)
