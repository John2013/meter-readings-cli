"""Адаптер газа."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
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

GAS_BASE_URL = "https://www.voloblgaz.ru"
GAS_ENDPOINT = "/phpscript/met-test.php"
GAS_REQUEST_HEADERS = {
    "Referer": "https://www.voloblgaz.ru/transmission-of-readings",
    "X-Requested-With": "XMLHttpRequest",
}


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


def _parse_response(payload: object) -> tuple[bool, str]:
    if isinstance(payload, list):
        if not payload:
            raise ProviderError("Сервис газа вернул пустой ответ.")
        status = _as_text(payload[0]).lower()
        message = _clean_message(payload[1]) if len(payload) > 1 else ""
        return status in {"1", "true"}, message
    if isinstance(payload, dict):
        raw_status = payload.get("status")
        if raw_status is None:
            raise ProviderError("Сервис газа вернул ответ без статуса.")
        status = _as_text(raw_status).lower()
        message = _clean_message(payload.get("message", payload.get("msg", "")))
        return status in {"1", "true", "ok", "success"}, message
    raise ProviderError("Сервис газа вернул неожиданный формат ответа.")


class GasProvider:
    service = Service.GAS

    def __init__(self, account: str, client: AsyncHttpClient) -> None:
        self._account = account
        self._client = client

    async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
        try:
            payload = await self._client.post_form_json(
                GAS_ENDPOINT,
                {"data": self._account, "step": "1"},
                headers=GAS_REQUEST_HEADERS,
            )
        except HttpError as exc:
            raise ProviderError(f"Не удалось получить показания газа: {exc}") from exc

        success, message = _parse_response(payload)
        if not success:
            raise ProviderError(message or "Сервис газа вернул ошибку.")
        if not message:
            raise ProviderError("Сервис газа не вернул предыдущее показание.")
        try:
            value = Decimal(message.replace(",", "."))
        except InvalidOperation as exc:
            raise ProviderError(f"Сервис газа вернул некорректное показание: {message!r}") from exc
        if value < 0:
            raise ProviderError("Сервис газа вернул отрицательное показание.")
        return {
            MeterKind.GAS: PreviousReading(
                kind=MeterKind.GAS,
                value=value,
                text=message.replace(",", "."),
            )
        }

    async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
        reading = readings.get(MeterKind.GAS)
        if reading is None:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.ERROR,
                message="Не задано показание газа.",
            )
        try:
            payload = await self._client.post_form_json(
                GAS_ENDPOINT,
                {
                    "data1": self._account,
                    "data2": reading.text,
                    "step": "2",
                },
                headers=GAS_REQUEST_HEADERS,
            )
        except HttpError as exc:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.ERROR,
                message=str(exc),
            )
        try:
            success, message = _parse_response(payload)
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
                message=message or "Показание газа передано.",
            )
        return SubmitResult(
            service=self.service,
            status=SubmitStatus.ERROR,
            message=message or "Сервис газа отклонил показание.",
        )
