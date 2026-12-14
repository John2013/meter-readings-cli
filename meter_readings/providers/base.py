"""Контракт адаптера услуги."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Protocol, runtime_checkable

from meter_readings.models import (
    MeterKind,
    PreviousReading,
    ReadingValue,
    Service,
    SubmitResult,
)

CaptchaPrompt = Callable[[str, str | None], Awaitable[str]]


@runtime_checkable
class Provider(Protocol):
    service: Service

    async def fetch_last(self) -> dict[MeterKind, PreviousReading]: ...

    async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult: ...
