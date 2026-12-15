"""Тесты адаптера электроэнергии."""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable
from decimal import Decimal
from urllib.parse import parse_qs

import httpx

from meter_readings.http import AsyncHttpClient
from meter_readings.models import (
    MeterKind,
    ProviderError,
    ReadingValue,
    Service,
    SubmitStatus,
)
from meter_readings.providers.base import Provider
from meter_readings.providers.electricity import (
    ELECTRICITY_BASE_URL,
    ELECTRICITY_ENDPOINT,
    ELECTRICITY_PAGE_URL,
    ElectricityProvider,
)
from tests.config_fixture import CONFIG

METER_SERIAL = "00000000000"


def info(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "ls": CONFIG.electricity_account,
        "ls_get": f"{CONFIG.electricity_account}_Электроснабжение",
        "address": "000000, Тестоград, ул. Тестовая, д. 1, кв. 1",
        "ls_name": "",
        "get": "Электроснабжение",
        "org": "Энергосбыт",
        "pay_kind": "Электроснабжение",
    }
    data.update(overrides)
    return data


def field(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "sch_num": METER_SERIAL,
        "status": "Исправен",
        "zone": "1",
        "label": "Показание по тарифной зоне Однотарифный",
        "value": 0,
        "old_value": "13938",
    }
    data.update(overrides)
    return data


def ls_entry(
    *,
    info_overrides: dict[str, object] | None = None,
    fields: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "info": info(**(info_overrides or {})),
        "fields": fields if fields is not None else [field()],
    }


def form_payload(
    *,
    entries: list[dict[str, object]] | None = None,
    errors: list[object] | None = None,
) -> dict[str, object]:
    return {
        "errors": errors or [],
        "success": "",
        "LS": entries if entries is not None else [ls_entry()],
        "info": [],
        "fields": [],
    }


def json_response(payload: object) -> httpx.Response:
    return httpx.Response(200, content=json.dumps(payload, ensure_ascii=False).encode())


def electricity_client(handler: Callable[[httpx.Request], httpx.Response]) -> AsyncHttpClient:
    return AsyncHttpClient(ELECTRICITY_BASE_URL, transport=httpx.MockTransport(handler))


class ElectricityProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_last_requests_page_and_form_and_parses_previous(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            return json_response(form_payload())

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.fetch_last()
        finally:
            await client.aclose()

        self.assertIsInstance(provider, Provider)
        self.assertEqual(result[MeterKind.ELECTRICITY].value, Decimal("13938"))
        self.assertEqual(result[MeterKind.ELECTRICITY].text, "13938")
        self.assertEqual([request.method for request in requests], ["GET", "POST"])
        self.assertEqual(requests[0].url.path, ELECTRICITY_PAGE_URL)
        self.assertEqual(requests[1].url.path, ELECTRICITY_ENDPOINT)
        self.assertEqual(requests[1].headers["x-requested-with"], "XMLHttpRequest")
        self.assertIn(ELECTRICITY_PAGE_URL, requests[1].headers["referer"])
        form = parse_qs(requests[1].content.decode())
        self.assertEqual(
            form,
            {
                "ls": [CONFIG.electricity_account],
                "flat": [CONFIG.flat],
                "source": ["site"],
            },
        )

    async def test_fetch_last_errors(self) -> None:
        cases: list[tuple[str, Callable[[], httpx.Response]]] = [
            ("bad json", lambda: httpx.Response(200, content=b"bad json")),
            ("http 500", lambda: httpx.Response(500, text="fail")),
            ("not dict", lambda: httpx.Response(200, content=b"[]")),
            (
                "wrong account",
                lambda: json_response(
                    form_payload(
                        entries=[],
                        errors=[
                            "Показания не переданы:",
                            "Лицевой счет или квартира указаны неверно",
                        ],
                    )
                ),
            ),
            (
                "epd marker",
                lambda: json_response({"errors": ["pd:123"], "success": "", "LS": []}),
            ),
            ("empty ls", lambda: json_response(form_payload(entries=[]))),
            (
                "okpu only",
                lambda: json_response(
                    form_payload(
                        entries=[
                            ls_entry(
                                info_overrides={"get": "Электроснабжение ОКПУ"},
                            )
                        ]
                    )
                ),
            ),
            (
                "multiple ls",
                lambda: json_response(form_payload(entries=[ls_entry(), ls_entry()])),
            ),
            (
                "multiple fields",
                lambda: json_response(
                    form_payload(
                        entries=[
                            ls_entry(
                                fields=[
                                    field(),
                                    field(label="Показание по тарифной зоне Ночь"),
                                ]
                            )
                        ]
                    )
                ),
            ),
            (
                "faulty meter",
                lambda: json_response(
                    form_payload(entries=[ls_entry(fields=[field(status="Неисправен")])])
                ),
            ),
            (
                "empty old value",
                lambda: json_response(
                    form_payload(entries=[ls_entry(fields=[field(old_value="")])])
                ),
            ),
            (
                "bad old value",
                lambda: json_response(
                    form_payload(entries=[ls_entry(fields=[field(old_value="abc")])])
                ),
            ),
            (
                "negative old value",
                lambda: json_response(
                    form_payload(entries=[ls_entry(fields=[field(old_value="-1")])])
                ),
            ),
            (
                "missing ls",
                lambda: json_response(form_payload(entries=[ls_entry(info_overrides={"ls": ""})])),
            ),
            (
                "missing fields",
                lambda: json_response(form_payload(entries=[ls_entry(fields=[])])),
            ),
        ]
        for name, response_factory in cases:
            with self.subTest(case=name):

                def handler(request: httpx.Request, factory=response_factory) -> httpx.Response:
                    if request.method == "GET":
                        return httpx.Response(200, text="<html></html>")
                    return factory()

                client = electricity_client(handler)
                provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
                try:
                    with self.assertRaises(ProviderError):
                        await provider.fetch_last()
                finally:
                    await client.aclose()

    async def test_fetch_last_network_error(self) -> None:
        for fail_method in ("GET", "POST"):
            with self.subTest(method=fail_method):

                def handler(request: httpx.Request, fail=fail_method) -> httpx.Response:
                    if request.method == fail:
                        raise httpx.ConnectError("boom", request=request)
                    return httpx.Response(200, text="<html></html>")

                client = electricity_client(handler)
                provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
                try:
                    with self.assertRaises(ProviderError):
                        await provider.fetch_last()
                finally:
                    await client.aclose()

    async def test_submit_success_sends_fields_and_parses_success(self) -> None:
        requests: list[httpx.Request] = []
        success_text = (
            "Показания успешно переданы. Показания будут учтены в расчетах за Декабрь 2026 года"
        )

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            form = parse_qs(request.content.decode())
            if any(key.startswith("fields[") for key in form):
                return json_response(
                    {
                        "errors": [],
                        "success": success_text,
                        "LS": [],
                        "info": [],
                        "fields": [],
                        "suggest": True,
                    }
                )
            return json_response(form_payload())

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit(
                {
                    MeterKind.ELECTRICITY: ReadingValue(
                        kind=MeterKind.ELECTRICITY,
                        value=Decimal("13939"),
                        text="13939",
                    )
                }
            )
        finally:
            await client.aclose()

        self.assertEqual(result.service, Service.ELECTRICITY)
        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(result.message, success_text)
        self.assertEqual([request.method for request in requests], ["GET", "POST", "POST"])
        self.assertEqual(requests[2].url.path, ELECTRICITY_ENDPOINT)
        form = parse_qs(requests[2].content.decode())
        label = "Показание по тарифной зоне Однотарифный"
        self.assertEqual(
            form,
            {
                "ls": [CONFIG.electricity_account],
                "flat": [CONFIG.flat],
                "source": ["site"],
                f"fields[{label}][sch_num]": [METER_SERIAL],
                f"fields[{label}][zone]": ["1"],
                f"fields[{label}][get]": ["Электроснабжение"],
                f"fields[{label}][ls_get]": [f"{CONFIG.electricity_account}_Электроснабжение"],
                f"fields[{label}][pay_kind]": ["Электроснабжение"],
                f"fields[{label}][ls]": [CONFIG.electricity_account],
                f"fields[{label}][status]": ["Исправен"],
                f"fields[{label}][value]": ["13939"],
            },
        )

    async def test_submit_success_strips_html_message(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            form = parse_qs(request.content.decode())
            if any(key.startswith("fields[") for key in form):
                return json_response(
                    {
                        "errors": [],
                        "success": "<span>Показания <b>успешно</b> переданы</span>",
                    }
                )
            return json_response(form_payload())

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit(
                {
                    MeterKind.ELECTRICITY: ReadingValue(
                        kind=MeterKind.ELECTRICITY,
                        value=Decimal("13939"),
                        text="13939",
                    )
                }
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(result.message, "Показания успешно переданы")

    async def test_submit_service_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            form = parse_qs(request.content.decode())
            if any(key.startswith("fields[") for key in form):
                return json_response(
                    {
                        "errors": [
                            "Показания не переданы:",
                            "- не заполнено ни одно из показаний",
                        ],
                        "success": "",
                    }
                )
            return json_response(form_payload())

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit(
                {
                    MeterKind.ELECTRICITY: ReadingValue(
                        kind=MeterKind.ELECTRICITY,
                        value=Decimal("13939"),
                        text="13939",
                    )
                }
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertEqual(
            result.message,
            "Показания не переданы: - не заполнено ни одно из показаний",
        )

    async def test_submit_empty_error_element_reports_unavailable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            form = parse_qs(request.content.decode())
            if any(key.startswith("fields[") for key in form):
                return json_response({"errors": [""], "success": ""})
            return json_response(form_payload())

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit(
                {
                    MeterKind.ELECTRICITY: ReadingValue(
                        kind=MeterKind.ELECTRICITY,
                        value=Decimal("13939"),
                        text="13939",
                    )
                }
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertEqual(result.message, "Сервис временно недоступен. Попробуйте позже.")

    async def test_submit_returns_form_error_without_sending(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            return json_response(
                form_payload(
                    entries=[],
                    errors=[
                        "Показания не переданы:",
                        "Лицевой счет или квартира указаны неверно",
                    ],
                )
            )

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit(
                {
                    MeterKind.ELECTRICITY: ReadingValue(
                        kind=MeterKind.ELECTRICITY,
                        value=Decimal("13939"),
                        text="13939",
                    )
                }
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertIn("квартира указаны неверно", result.message)
        self.assertEqual([request.method for request in requests], ["GET", "POST"])

    async def test_submit_does_not_send_for_multiple_fields(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            return json_response(
                form_payload(
                    entries=[
                        ls_entry(
                            fields=[
                                field(),
                                field(label="Показание по тарифной зоне Ночь"),
                            ]
                        )
                    ]
                )
            )

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit(
                {
                    MeterKind.ELECTRICITY: ReadingValue(
                        kind=MeterKind.ELECTRICITY,
                        value=Decimal("13939"),
                        text="13939",
                    )
                }
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertIn("тарифных зон", result.message)
        self.assertEqual([request.method for request in requests], ["GET", "POST"])

    async def test_submit_malformed_response_returns_error(self) -> None:
        responses: list[Callable[[], httpx.Response]] = [
            lambda: httpx.Response(200, content=b"bad json"),
            lambda: json_response({}),
            lambda: json_response({"errors": [], "success": ""}),
            lambda: json_response({"errors": [], "success": 123}),
        ]
        for response_factory in responses:
            with self.subTest(response=response_factory):

                def handler(request: httpx.Request, factory=response_factory) -> httpx.Response:
                    if request.method == "GET":
                        return httpx.Response(200, text="<html></html>")
                    form = parse_qs(request.content.decode())
                    if any(key.startswith("fields[") for key in form):
                        return factory()
                    return json_response(form_payload())

                client = electricity_client(handler)
                provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
                try:
                    result = await provider.submit(
                        {
                            MeterKind.ELECTRICITY: ReadingValue(
                                kind=MeterKind.ELECTRICITY,
                                value=Decimal("13939"),
                                text="13939",
                            )
                        }
                    )
                finally:
                    await client.aclose()

                self.assertEqual(result.status, SubmitStatus.ERROR)

    async def test_submit_network_error_returns_error_result(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, text="<html></html>")
            form = parse_qs(request.content.decode())
            if any(key.startswith("fields[") for key in form):
                raise httpx.ReadTimeout("slow", request=request)
            return json_response(form_payload())

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit(
                {
                    MeterKind.ELECTRICITY: ReadingValue(
                        kind=MeterKind.ELECTRICITY,
                        value=Decimal("13939"),
                        text="13939",
                    )
                }
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)

    async def test_submit_without_reading_does_not_call_network(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return json_response(form_payload())

        client = electricity_client(handler)
        provider = ElectricityProvider(CONFIG.electricity_account, CONFIG.flat, client)
        try:
            result = await provider.submit({})
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertEqual(result.message, "Не задано показание электроэнергии.")
        self.assertEqual(calls, 0)


if __name__ == "__main__":
    unittest.main()
