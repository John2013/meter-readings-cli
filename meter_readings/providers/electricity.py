"""Заглушка адаптера электроэнергии."""

from __future__ import annotations

from collections.abc import Mapping

from meter_readings.models import (
    MeterKind,
    PreviousReading,
    ReadingValue,
    Service,
    SubmitResult,
    SubmitStatus,
)

UNAVAILABLE_MESSAGE = "Передача показаний электроэнергии временно недоступна — пропущено."


class ElectricityProvider:
    """Заглушка: сайт электроэнергии пока недоступен, запросы не отправляются."""

    service = Service.ELECTRICITY

    def __init__(self, account: str) -> None:
        self.account = account

    async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
        return {}

    async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
        return SubmitResult(
            service=self.service,
            status=SubmitStatus.UNAVAILABLE,
            message=UNAVAILABLE_MESSAGE,
        )
