"""Тесты асинхронного HTTP-клиента."""

from __future__ import annotations

import json
import unittest

import httpx

from meter_readings.http import AsyncHttpClient, HttpError


class AsyncHttpClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_headers_and_cookies_are_persisted(self) -> None:
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(
                    200,
                    text="first",
                    headers={"set-cookie": "session=abc; Path=/"},
                )
            return httpx.Response(200, text="second")

        client = AsyncHttpClient(
            "https://example.test/",
            headers={"X-Test": "1"},
            transport=httpx.MockTransport(handler),
        )
        try:
            first = await client.get_text("/first")
            second = await client.post_form_text("/second", {"a": "b"})
        finally:
            await client.aclose()

        self.assertEqual(first, "first")
        self.assertEqual(second, "second")
        self.assertEqual(requests[0].headers["x-test"], "1")
        self.assertIn("Mozilla/5.0", requests[0].headers["user-agent"])
        self.assertIn("ru-RU", requests[0].headers["accept-language"])
        self.assertIn("session=abc", requests[1].headers["cookie"])
        self.assertEqual(requests[1].content.decode(), "a=b")

    async def test_json_and_bytes(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/json":
                return httpx.Response(200, content=json.dumps([1, "26"]).encode())
            return httpx.Response(200, content=b"\xff\xd8image")

        client = AsyncHttpClient("https://example.test/", transport=httpx.MockTransport(handler))
        try:
            payload = await client.post_form_json("/json", {"step": "1"})
            image = await client.get_bytes("/image", params={"rand": "1"})
        finally:
            await client.aclose()

        self.assertEqual(payload, [1, "26"])
        self.assertEqual(image, b"\xff\xd8image")

    async def test_http_error_status(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="fail")

        client = AsyncHttpClient("https://example.test/", transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(HttpError) as ctx:
                await client.get_text("/fail")
        finally:
            await client.aclose()

        self.assertEqual(ctx.exception.status_code, 500)

    async def test_network_error_is_wrapped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom", request=request)

        client = AsyncHttpClient("https://example.test/", transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(HttpError) as ctx:
                await client.get_text("/fail")
        finally:
            await client.aclose()

        self.assertIn("Сетевая ошибка", str(ctx.exception))

    async def test_timeout_is_wrapped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        client = AsyncHttpClient("https://example.test/", transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(HttpError) as ctx:
                await client.get_text("/slow")
        finally:
            await client.aclose()

        self.assertIn("Таймаут", str(ctx.exception))

    async def test_invalid_json_is_wrapped(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not json")

        client = AsyncHttpClient("https://example.test/", transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(HttpError):
                await client.post_form_json("/json", {})
        finally:
            await client.aclose()


if __name__ == "__main__":
    unittest.main()
