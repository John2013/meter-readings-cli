"""Тесты адаптера газа."""

from __future__ import annotations

import json
import unittest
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
from meter_readings.providers.gas import GasProvider
from tests.config_fixture import CONFIG


def gas_client(handler) -> AsyncHttpClient:
    return AsyncHttpClient("https://www.voloblgaz.ru", transport=httpx.MockTransport(handler))


class GasProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_last_parses_response_and_sends_expected_form(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, content=json.dumps([1, "26"]).encode())

        client = gas_client(handler)
        provider = GasProvider(CONFIG.gas_account, client)
        try:
            result = await provider.fetch_last()
        finally:
            await client.aclose()

        self.assertIsInstance(provider, Provider)
        self.assertEqual(result[MeterKind.GAS].value, Decimal("26"))
        self.assertEqual(result[MeterKind.GAS].text, "26")
        self.assertEqual(requests[0].method, "POST")
        self.assertEqual(requests[0].url.path, "/phpscript/met-test.php")
        self.assertEqual(requests[0].headers["x-requested-with"], "XMLHttpRequest")
        self.assertIn("voloblgaz.ru", requests[0].headers["referer"])
        form = parse_qs(requests[0].content.decode())
        self.assertEqual(form, {"data": [CONFIG.gas_account], "step": ["1"]})

    async def test_fetch_last_errors(self) -> None:
        cases: list[object] = [
            httpx.Response(200, text=""),
            httpx.Response(200, content=b"[]"),
            httpx.Response(200, content=b"bad json"),
            httpx.Response(200, content=b'"oops"'),
            httpx.Response(200, content=json.dumps([0, "не найден"]).encode()),
            httpx.Response(200, content=json.dumps([1, "abc"]).encode()),
            httpx.Response(500, text="fail"),
        ]
        for response in cases:
            with self.subTest(response=response):
                client = gas_client(lambda request, response=response: response)
                provider = GasProvider(CONFIG.gas_account, client)
                try:
                    with self.assertRaises(ProviderError):
                        await provider.fetch_last()
                finally:
                    await client.aclose()

    async def test_fetch_last_network_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom", request=request)

        client = gas_client(handler)
        provider = GasProvider(CONFIG.gas_account, client)
        try:
            with self.assertRaises(ProviderError):
                await provider.fetch_last()
        finally:
            await client.aclose()

    async def test_submit_success(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                content=json.dumps([1, "Показания успешно переданы!"]).encode(),
            )

        client = gas_client(handler)
        provider = GasProvider(CONFIG.gas_account, client)
        try:
            result = await provider.submit(
                {MeterKind.GAS: ReadingValue(kind=MeterKind.GAS, value=Decimal("29"), text="29")}
            )
        finally:
            await client.aclose()

        self.assertEqual(result.service, Service.GAS)
        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertIn("успешно", result.message.lower())
        form = parse_qs(requests[0].content.decode())
        self.assertEqual(
            form,
            {"data1": [CONFIG.gas_account], "data2": ["29"], "step": ["2"]},
        )

    async def test_submit_success_strips_html_message(self) -> None:
        html_message = (
            "<span style='font-size:20px;font-weight:normal;text-transform:none;"
            "color:#008000;'>Данные успешно отправлены!</span></p></div>"
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=json.dumps([1, html_message]).encode())

        client = gas_client(handler)
        provider = GasProvider(CONFIG.gas_account, client)
        try:
            result = await provider.submit(
                {MeterKind.GAS: ReadingValue(kind=MeterKind.GAS, value=Decimal("29"), text="29")}
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(result.message, "Данные успешно отправлены!")

    async def test_submit_service_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=json.dumps([0, "Неверный ввод"]).encode())

        client = gas_client(handler)
        provider = GasProvider(CONFIG.gas_account, client)
        try:
            result = await provider.submit(
                {MeterKind.GAS: ReadingValue(kind=MeterKind.GAS, value=Decimal("29"), text="29")}
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertEqual(result.message, "Неверный ввод")

    async def test_submit_network_error_returns_error_result(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        client = gas_client(handler)
        provider = GasProvider(CONFIG.gas_account, client)
        try:
            result = await provider.submit(
                {MeterKind.GAS: ReadingValue(kind=MeterKind.GAS, value=Decimal("29"), text="29")}
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)

    async def test_submit_without_reading_does_not_call_network(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, content=b"[1]")

        client = gas_client(handler)
        provider = GasProvider(CONFIG.gas_account, client)
        try:
            result = await provider.submit({})
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertEqual(calls, 0)


if __name__ == "__main__":
    unittest.main()
