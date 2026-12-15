"""Адаптер электроэнергии."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from meter_readings.http import AsyncHttpClient, HttpError
from meter_readings.models import (
    MeterKind,
    PreviousReading,
    ProviderError,
    ReadingValue,
    Service,
    SubmitResult,
    SubmitStatus,
)

ELECTRICITY_BASE_URL = "https://sevesk.ru"
ELECTRICITY_PAGE_URL = "/populace/pribory-ucheta/peredat_pokazaniya_elektroschyetchika/"
ELECTRICITY_ENDPOINT = "/private/easy_pok/"
ELECTRICITY_REQUEST_HEADERS = {
    "Referer": f"{ELECTRICITY_BASE_URL}{ELECTRICITY_PAGE_URL}",
    "X-Requested-With": "XMLHttpRequest",
}
SERVICE_NAME = "Электроснабжение"
UNSUPPORTED_SERVICE_NAME = "Электроснабжение ОКПУ"
STATUS_OK = "Исправен"


@dataclass(frozen=True)
class ElectricityForm:
    ls: str
    ls_get: str
    service: str
    pay_kind: str
    label: str
    sch_num: str
    zone: str
    status: str
    previous: PreviousReading


def _as_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value).strip()


def _clean_message(value: object) -> str:
    text = _as_text(value)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(html.unescape(text).split())


def _error_text(errors: object) -> str:
    if errors is None:
        return ""
    if not isinstance(errors, list):
        raise ProviderError("Сервис электроэнергии вернул некорректный список ошибок.")
    parts: list[str] = []
    for item in errors:
        cleaned = _clean_message(item)
        parts.append(cleaned or "Сервис временно недоступен. Попробуйте позже.")
    return " ".join(parts)


def _require_text(source: Mapping[str, object], key: str, description: str) -> str:
    value = _as_text(source.get(key))
    if not value:
        raise ProviderError(
            f"Сервис электроэнергии вернул неполные данные: отсутствует {description}."
        )
    return value


def _parse_form_payload(payload: object) -> ElectricityForm:
    if not isinstance(payload, dict):
        raise ProviderError("Сервис электроэнергии вернул неожиданный формат ответа.")

    raw_errors = payload.get("errors", [])
    if not isinstance(raw_errors, list):
        raise ProviderError("Сервис электроэнергии вернул некорректный список ошибок.")
    if any("pd:" in _as_text(item).lower() for item in raw_errors):
        raise ProviderError(
            "Сервис электроэнергии требует неподдерживаемый поток передачи ЕПД/ОКПУ."
        )
    error_message = _error_text(raw_errors)
    if error_message:
        raise ProviderError(error_message)

    ls_entries = payload.get("LS")
    if not isinstance(ls_entries, list):
        raise ProviderError("Сервис электроэнергии не вернул список лицевых счетов.")

    electric_entries: list[tuple[dict[str, object], object]] = []
    for entry in ls_entries:
        if not isinstance(entry, dict):
            continue
        entry_info = entry.get("info")
        if not isinstance(entry_info, dict):
            continue
        service = _as_text(entry_info.get("get"))
        if service == SERVICE_NAME:
            electric_entries.append((entry_info, entry.get("fields")))
        elif service == UNSUPPORTED_SERVICE_NAME:
            raise ProviderError(
                "Сервис электроэнергии вернул неподдерживаемый тип счётчика "
                f"«{UNSUPPORTED_SERVICE_NAME}»."
            )

    if not electric_entries:
        raise ProviderError("Сервис электроэнергии не вернул данные счётчика электроэнергии.")
    if len(electric_entries) > 1:
        raise ProviderError(
            "Сервис электроэнергии вернул несколько лицевых счетов электроэнергии — "
            "это не поддерживается."
        )

    info, raw_fields = electric_entries[0]
    ls = _require_text(info, "ls", "лицевой счёт")
    ls_get = _require_text(info, "ls_get", "идентификатор лицевого счёта")
    service = _require_text(info, "get", "тип услуги")
    pay_kind = _require_text(info, "pay_kind", "вид оплаты")

    if not isinstance(raw_fields, list):
        raise ProviderError("Сервис электроэнергии не вернул поля счётчика.")
    fields = [
        field for field in raw_fields if isinstance(field, dict) and _as_text(field.get("label"))
    ]
    if not fields:
        raise ProviderError("Сервис электроэнергии не вернул поля для передачи показания.")
    if len(fields) > 1:
        raise ProviderError(
            "Сервис электроэнергии вернул несколько тарифных зон — "
            "передача таких показаний не поддерживается."
        )

    field = fields[0]
    label = _require_text(field, "label", "название поля")
    status = _require_text(field, "status", "статус счётчика")
    if status != STATUS_OK:
        raise ProviderError(
            f"Передача показаний электроэнергии невозможна: счётчик в статусе «{status}»."
        )
    sch_num = _require_text(field, "sch_num", "заводской номер счётчика")
    zone = _require_text(field, "zone", "тарифную зону")

    old_text = _as_text(field.get("old_value")).replace(",", ".")
    if not old_text:
        raise ProviderError("Сервис электроэнергии не вернул предыдущее показание.")
    try:
        old_value = Decimal(old_text)
    except InvalidOperation as exc:
        raise ProviderError(
            f"Сервис электроэнергии вернул некорректное предыдущее показание: {old_text!r}."
        ) from exc
    if old_value < 0:
        raise ProviderError("Сервис электроэнергии вернул отрицательное предыдущее показание.")

    return ElectricityForm(
        ls=ls,
        ls_get=ls_get,
        service=service,
        pay_kind=pay_kind,
        label=label,
        sch_num=sch_num,
        zone=zone,
        status=status,
        previous=PreviousReading(
            kind=MeterKind.ELECTRICITY,
            value=old_value,
            text=old_text,
        ),
    )


class ElectricityProvider:
    service = Service.ELECTRICITY

    def __init__(self, account: str, flat: str, client: AsyncHttpClient) -> None:
        self._account = account
        self._flat = flat
        self._client = client

    async def _load_form(self) -> ElectricityForm:
        try:
            await self._client.get_text(ELECTRICITY_PAGE_URL)
            payload = await self._client.post_form_json(
                ELECTRICITY_ENDPOINT,
                {"ls": self._account, "flat": self._flat, "source": "site"},
                headers=ELECTRICITY_REQUEST_HEADERS,
            )
        except HttpError as exc:
            raise ProviderError(
                f"Не удалось получить данные счётчика электроэнергии: {exc}"
            ) from exc
        return _parse_form_payload(payload)

    async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
        form = await self._load_form()
        return {MeterKind.ELECTRICITY: form.previous}

    async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
        reading = readings.get(MeterKind.ELECTRICITY)
        if reading is None:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.ERROR,
                message="Не задано показание электроэнергии.",
            )
        try:
            form = await self._load_form()
        except ProviderError as exc:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.ERROR,
                message=str(exc),
            )

        prefix = f"fields[{form.label}]"
        data = {
            "ls": form.ls,
            "flat": self._flat,
            "source": "site",
            f"{prefix}[sch_num]": form.sch_num,
            f"{prefix}[zone]": form.zone,
            f"{prefix}[get]": form.service,
            f"{prefix}[ls_get]": form.ls_get,
            f"{prefix}[pay_kind]": form.pay_kind,
            f"{prefix}[ls]": form.ls,
            f"{prefix}[status]": form.status,
            f"{prefix}[value]": reading.text,
        }
        try:
            payload = await self._client.post_form_json(
                ELECTRICITY_ENDPOINT,
                data,
                headers=ELECTRICITY_REQUEST_HEADERS,
            )
        except HttpError as exc:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.ERROR,
                message=str(exc),
            )

        try:
            success, message = _parse_submit_payload(payload)
        except ProviderError as exc:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.ERROR,
                message=str(exc),
            )
        if success:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.SUCCESS,
                message=message,
            )
        return SubmitResult(
            service=self.service,
            status=SubmitStatus.ERROR,
            message=message,
        )


def _parse_submit_payload(payload: object) -> tuple[bool, str]:
    if not isinstance(payload, dict):
        raise ProviderError("Сервис электроэнергии вернул неожиданный формат ответа.")
    if "errors" not in payload and "success" not in payload:
        raise ProviderError("Сервис электроэнергии вернул ответ без статуса.")

    error_message = _error_text(payload.get("errors"))
    if error_message:
        return False, error_message

    raw_success = payload.get("success")
    if raw_success is not None and not isinstance(raw_success, str):
        raise ProviderError("Сервис электроэнергии вернул некорректное сообщение об успехе.")
    success_message = _clean_message(raw_success)
    if not success_message:
        raise ProviderError("Сервис электроэнергии вернул ответ без результата.")
    return True, success_message
