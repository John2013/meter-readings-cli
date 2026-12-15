"""Тесты адаптера воды."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import unittest
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs

import httpx

from meter_readings.http import AsyncHttpClient
from meter_readings.models import (
    MeterKind,
    ProviderError,
    ReadingValue,
    Service,
    SubmitResult,
    SubmitStatus,
)
from meter_readings.providers.base import CaptchaPrompt, Provider
from meter_readings.providers.water import (
    WATER_BASE_URL,
    WaterProvider,
    classify_water_response,
    create_auto_captcha_prompt,
    create_captcha_prompt,
    parse_water_form,
)

FIXTURE_HTML = (Path(__file__).parent / "fixtures" / "water_form.html").read_text(encoding="utf-8")
CAPTCHA_FIXTURE = Path(__file__).parent / "fixtures" / "captcha" / "01.jpg"
ACCOUNT = "00000000"
FLAT = "1"
CAPTCHA_BYTES = b"\xff\xd8fakejpg"


def form_data(request: httpx.Request) -> dict[str, str]:
    parsed = parse_qs(request.content.decode(), keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items()}


class FakeWaterServer:
    def __init__(
        self,
        *,
        save_responses: list[str] | None = None,
        ajax_payload: object | None = None,
        html: str | None = None,
        error_on_save: bool = False,
        error_on_first_request: bool = False,
        captcha_bytes: bytes = CAPTCHA_BYTES,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.save_responses = save_responses or ["Показания успешно переданы!"]
        self.ajax_payload = (
            ajax_payload if ajax_payload is not None else {"result": {"АДРЕС": "ТЕСТОВЫЙ АДРЕС"}}
        )
        self.html = html if html is not None else FIXTURE_HTML
        self.error_on_save = error_on_save
        self.error_on_first_request = error_on_first_request
        self.captcha_bytes = captcha_bytes
        self.save_attempts = 0
        self.captcha_requests = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error_on_first_request:
            raise httpx.ConnectError("boom", request=request)
        if request.method == "GET" and request.url.path == "/page.php":
            return httpx.Response(
                200,
                text="<html>page</html>",
                headers={"set-cookie": "PHPSESSID=test; Path=/"},
            )
        if request.method == "POST" and request.url.path == "/ajax.php":
            return httpx.Response(200, content=json.dumps(self.ajax_payload).encode())
        if request.method == "POST" and request.url.path == "/page.php":
            data = form_data(request)
            action = data.get("action")
            if action == "checkLS":
                return httpx.Response(200, text=self.html)
            if action == "SaveStatements":
                if self.error_on_save:
                    raise httpx.ConnectError("save failed", request=request)
                index = min(self.save_attempts, len(self.save_responses) - 1)
                self.save_attempts += 1
                return httpx.Response(200, text=self.save_responses[index])
        if request.method == "GET" and request.url.path == "/lib/js/captcha/vasplusCaptcha.php":
            self.captcha_requests += 1
            return httpx.Response(200, content=self.captcha_bytes)
        return httpx.Response(404, text="not found")


class RecordingPrompt:
    def __init__(self, answers: list[str]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, str | None]] = []
        self.paths: list[Path] = []

    async def __call__(self, image_path: str, error: str | None = None) -> str:
        path = Path(image_path)
        if not path.exists():
            raise AssertionError(f"Файл капчи не создан: {image_path}")
        if path.read_bytes() != CAPTCHA_BYTES:
            raise AssertionError("Файл капчи содержит неверные данные")
        self.calls.append((image_path, error))
        self.paths.append(path)
        if not self.answers:
            raise AssertionError("Не ожидался запрос кода капчи")
        return self.answers.pop(0)


def water_provider(
    server: FakeWaterServer | None = None,
    prompt: RecordingPrompt | None = None,
    handler=None,
) -> tuple[WaterProvider, FakeWaterServer, AsyncHttpClient]:
    fake = server or FakeWaterServer()
    client = AsyncHttpClient(
        WATER_BASE_URL,
        transport=httpx.MockTransport(handler or fake.handler),
    )
    provider = WaterProvider(
        ACCOUNT,
        FLAT,
        client,
        captcha_prompt=prompt,
    )
    return provider, fake, client


class WaterFormParsingTests(unittest.TestCase):
    def test_parse_form_extracts_fields(self) -> None:
        form = parse_water_form(FIXTURE_HTML)

        self.assertEqual(
            form.action_url,
            "https://lk.wodoswet.ru/page.php?page=lk-counter-no-auth",
        )
        self.assertEqual(
            form.meter_input_names,
            {
                MeterKind.HOT_WATER: "sch_1110062_num_2",
                MeterKind.COLD_WATER: "sch_1110061_num_1",
            },
        )
        self.assertEqual(form.previous[MeterKind.HOT_WATER].value, Decimal("482.917"))
        self.assertEqual(form.previous[MeterKind.COLD_WATER].value, Decimal("401.422"))
        self.assertEqual(form.email, "test@example.ru")
        self.assertEqual(
            form.captcha_url,
            "https://lk.wodoswet.ru/lib/js/captcha/vasplusCaptcha.php?rand=88566288",
        )
        self.assertEqual(
            form.hidden_fields["val_1110061_num_1"],
            "1110061#30.11.26#1#0#0500",
        )
        self.assertEqual(form.hidden_fields["action"], "SaveStatements")
        self.assertEqual(form.hidden_fields["LS"], "00000000")

    def test_parse_errors(self) -> None:
        cases = {
            "без формы": FIXTURE_HTML.replace('id="sendCounters"', 'id="other"'),
            "неизвестный счётчик": FIXTURE_HTML.replace(
                "Холодное водоснабжение", "Неизвестная услуга"
            ),
            "без предыдущего значения": FIXTURE_HTML.replace("<td>401.422</td>", "<td>—</td>"),
            "без капчи": FIXTURE_HTML.replace("captchaimg", "otherimg").replace(
                "lib/js/captcha/vasplusCaptcha.php", "lib/js/img/other.php"
            ),
        }
        for name, html in cases.items():
            with self.subTest(name=name), self.assertRaises(ProviderError):
                parse_water_form(html)

    def test_response_classification(self) -> None:
        self.assertEqual(classify_water_response("Показания успешно переданы!")[0], "success")
        self.assertEqual(classify_water_response("Неверный код капчи")[0], "captcha")
        self.assertEqual(classify_water_response("Ошибка сохранения")[0], "error")

        hot = ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484")
        cold = ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398")
        success_html = FIXTURE_HTML.replace("<td>482.917</td>", "<td>484</td>").replace(
            "<td>401.422</td>", "<td>398</td>"
        )
        self.assertEqual(classify_water_response(success_html, hot, cold)[0], "success")

        partial_html = FIXTURE_HTML.replace("<td>482.917</td>", "<td>484</td>") + (
            '<div class="alert alert-info"><strong>Внимание!</strong><br>'
            "Отрицательный расход по счетчику. Услуга: Холодное водоснабжение."
            "</div>"
        )
        status, message = classify_water_response(partial_html, hot, cold)
        self.assertEqual(status, "error")
        self.assertIn("Отрицательный расход", message)

        duplicate_html = FIXTURE_HTML.replace("<td>482.917</td>", "<td>484</td>") + (
            '<div class="alert alert-info">За текущую дату уже есть показания. '
            "Услуга: ХВ для нужд ГВС.</div>"
        )
        status, message = classify_water_response(duplicate_html, hot, cold)
        self.assertEqual(status, "error")
        self.assertIn("уже есть показания", message)

        cold_rounded = ReadingValue(MeterKind.COLD_WATER, Decimal("402"), "402")
        duplicate_success_html = FIXTURE_HTML.replace("<td>482.917</td>", "<td>484</td>").replace(
            "<td>401.422</td>", "<td>402</td>"
        ) + (
            '<div class="alert alert-info">За текущую дату уже есть показания. '
            "Услуга: ХВ для нужд ГВС.</div>"
        )
        status, message = classify_water_response(duplicate_success_html, hot, cold_rounded)
        self.assertEqual(status, "success")
        self.assertIn("уже переданы", message)


class WaterProviderFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_last_uses_session_and_extracts_previous(self) -> None:
        provider, fake, client = water_provider()
        try:
            result = await provider.fetch_last()
        finally:
            await client.aclose()

        self.assertIsInstance(provider, Provider)
        self.assertEqual(result[MeterKind.HOT_WATER].value, Decimal("482.917"))
        self.assertEqual(result[MeterKind.COLD_WATER].value, Decimal("401.422"))
        self.assertEqual(len(fake.requests), 3)
        self.assertEqual(fake.requests[0].method, "GET")
        self.assertEqual(fake.requests[1].url.path, "/ajax.php")
        self.assertIn("PHPSESSID=test", fake.requests[1].headers.get("cookie", ""))
        ajax_data = form_data(fake.requests[1])
        self.assertEqual(
            ajax_data,
            {"action": "checkFlatLS", "ls": ACCOUNT, "flat": FLAT},
        )
        check_data = form_data(fake.requests[2])
        self.assertEqual(check_data["action"], "checkLS")
        self.assertEqual(check_data["LS"], ACCOUNT)
        self.assertEqual(check_data["flat"], FLAT)
        self.assertEqual(check_data["address"], "ТЕСТОВЫЙ АДРЕС")

    async def test_fetch_last_errors(self) -> None:
        cases = {
            "нет лицевого счёта": FakeWaterServer(ajax_payload={"result": None}),
            "неожиданный ответ ajax": FakeWaterServer(ajax_payload=[1, 2]),
            "битый json": None,
            "сетевая ошибка": None,
        }
        for name, server in cases.items():
            with self.subTest(name=name):
                if name == "битый json":

                    def handler(request: httpx.Request) -> httpx.Response:
                        if request.url.path == "/ajax.php":
                            return httpx.Response(200, text="not json")
                        return httpx.Response(200, text="page")

                    provider, _fake, client = water_provider(handler=handler)
                elif name == "сетевая ошибка":
                    provider, _fake, client = water_provider(
                        server=FakeWaterServer(error_on_first_request=True)
                    )
                else:
                    provider, _fake, client = water_provider(server=server)
                try:
                    with self.assertRaises(ProviderError):
                        await provider.fetch_last()
                finally:
                    await client.aclose()

    async def test_submit_success_sends_form_and_cleans_captcha(self) -> None:
        prompt = RecordingPrompt(["8888"])
        provider, fake, client = water_provider(prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            result = await provider.submit(readings)
        finally:
            await client.aclose()

        self.assertEqual(result.service, Service.WATER)
        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(len(prompt.calls), 1)
        self.assertIsNone(prompt.calls[0][1])
        self.assertFalse(prompt.paths[0].exists())
        self.assertEqual(fake.captcha_requests, 1)
        save_requests = [
            request
            for request in fake.requests
            if request.method == "POST"
            and request.url.path == "/page.php"
            and form_data(request).get("action") == "SaveStatements"
        ]
        self.assertEqual(len(save_requests), 1)
        data = form_data(save_requests[0])
        self.assertEqual(data["action"], "SaveStatements")
        self.assertEqual(data["LS"], ACCOUNT)
        self.assertEqual(data["sch_1110062_num_2"], "484")
        self.assertEqual(data["sch_1110061_num_1"], "398")
        self.assertEqual(data["val_1110061_num_1"], "1110061#30.11.26#1#0#0500")
        self.assertEqual(data["email"], "test@example.ru")
        self.assertEqual(data["mobile"], "")
        self.assertEqual(data["vpb_captcha_code"], "8888")

    async def test_submit_retries_after_wrong_captcha(self) -> None:
        prompt = RecordingPrompt(["1111", "2222"])
        server = FakeWaterServer(
            save_responses=["Неверный код капчи", "Показания успешно переданы!"]
        )
        provider, fake, client = water_provider(server=server, prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            result = await provider.submit(readings)
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(len(prompt.calls), 2)
        self.assertIsNone(prompt.calls[0][1])
        self.assertIsNotNone(prompt.calls[1][1])
        self.assertIn("Неверный код", prompt.calls[1][1] or "")
        self.assertEqual(fake.captcha_requests, 2)
        self.assertEqual(fake.save_attempts, 2)
        self.assertTrue(all(not path.exists() for path in prompt.paths))

    async def test_submit_stops_after_three_wrong_captchas(self) -> None:
        prompt = RecordingPrompt(["1", "2", "3"])
        server = FakeWaterServer(save_responses=["Неверный код капчи"])
        provider, fake, client = water_provider(server=server, prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            result = await provider.submit(readings)
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertIn("Попытки исчерпаны", result.message)
        self.assertEqual(len(prompt.calls), 3)
        self.assertEqual(fake.save_attempts, 3)

    async def test_empty_captcha_cancels_without_sending(self) -> None:
        prompt = RecordingPrompt([""])
        provider, fake, client = water_provider(prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            result = await provider.submit(readings)
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertIn("отмен", result.message.lower())
        self.assertEqual(fake.save_attempts, 0)
        self.assertTrue(all(not path.exists() for path in prompt.paths))

    async def test_submit_service_error(self) -> None:
        prompt = RecordingPrompt(["1111"])
        server = FakeWaterServer(save_responses=["Ошибка сохранения"])
        provider, fake, client = water_provider(server=server, prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            result = await provider.submit(readings)
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertEqual(result.message, "Сервис воды вернул неожиданный ответ.")
        self.assertEqual(fake.save_attempts, 1)

    async def test_submit_partial_water_reports_server_message(self) -> None:
        prompt = RecordingPrompt(["1111"])
        partial_html = FIXTURE_HTML.replace("<td>482.917</td>", "<td>484</td>") + (
            '<div class="alert alert-info"><strong>Внимание!</strong><br>'
            "Отрицательный расход по счетчику. Услуга: Холодное водоснабжение."
            "</div>"
        )
        server = FakeWaterServer(save_responses=[partial_html])
        provider, _fake, client = water_provider(server=server, prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            result = await provider.submit(readings)
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertIn("Отрицательный расход", result.message)
        self.assertEqual(_fake.save_attempts, 1)

    async def test_submit_network_error_on_save_returns_error_and_cleans_up(self) -> None:
        prompt = RecordingPrompt(["1111"])
        server = FakeWaterServer(error_on_save=True)
        provider, _fake, client = water_provider(server=server, prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            result = await provider.submit(readings)
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertFalse(prompt.paths[0].exists())

    async def test_submit_without_both_readings_does_not_use_network(self) -> None:
        provider, fake, client = water_provider(prompt=RecordingPrompt(["1"]))
        try:
            result = await provider.submit(
                {MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484")}
            )
        finally:
            await client.aclose()

        self.assertEqual(result.status, SubmitStatus.ERROR)
        self.assertEqual(fake.requests, [])


class CaptchaPromptTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_fallback_prints_path_and_error(self) -> None:
        opened: list[str] = []
        inputs: list[str] = []
        output: list[str] = []

        def fake_open(path: str) -> bool:
            opened.append(path)
            return False

        def fake_input(prompt: str) -> str:
            inputs.append(prompt)
            return " 1234 "

        prompt = create_captcha_prompt(
            open_image=fake_open,
            input_fn=fake_input,
            output=output.append,
        )
        code = await prompt("/tmp/captcha.jpg", "Неверный код")

        self.assertEqual(code, "1234")
        self.assertEqual(opened, ["/tmp/captcha.jpg"])
        self.assertEqual(inputs, ["Код с картинки: "])
        self.assertTrue(any("Неверный код" in line for line in output))
        self.assertTrue(any("/tmp/captcha.jpg" in line for line in output))

    async def test_prompt_does_not_block_event_loop(self) -> None:
        def slow_input(prompt: str) -> str:
            time.sleep(0.05)
            return "1234"

        prompt = create_captcha_prompt(
            open_image=lambda path: True,
            input_fn=slow_input,
            output=lambda text: None,
        )
        ticks = 0

        async def ticker() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.005)
                ticks += 1

        task = asyncio.create_task(ticker())
        try:
            code = await prompt("fake.jpg", None)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        self.assertEqual(code, "1234")
        self.assertGreater(ticks, 0)


class AutoCaptchaPromptTests(unittest.IsolatedAsyncioTestCase):
    async def test_returns_recognized_code_without_manual_input(self) -> None:
        seen: list[str] = []
        manual_calls: list[tuple[str, str | None]] = []
        output: list[str] = []

        def recognizer(path: str) -> str | None:
            seen.append(path)
            return "2866"

        async def manual(path: str, error: str | None = None) -> str:
            manual_calls.append((path, error))
            return "0000"

        prompt = create_auto_captcha_prompt(
            manual_prompt=manual,
            recognizer=recognizer,
            output=output.append,
        )
        code = await prompt("captcha.jpg", "Неверный код")

        self.assertEqual(code, "2866")
        self.assertEqual(seen, ["captcha.jpg"])
        self.assertEqual(manual_calls, [])
        self.assertTrue(any("Неверный код" in line for line in output))
        self.assertTrue(any("2866" in line for line in output))

    async def test_falls_back_when_not_recognized(self) -> None:
        manual_calls: list[tuple[str, str | None]] = []

        async def manual(path: str, error: str | None = None) -> str:
            manual_calls.append((path, error))
            return "1234"

        prompt = create_auto_captcha_prompt(
            manual_prompt=manual,
            recognizer=lambda path: None,
            output=lambda text: None,
        )
        code = await prompt("captcha.jpg", "Ошибка капчи")

        self.assertEqual(code, "1234")
        self.assertEqual(manual_calls, [("captcha.jpg", "Ошибка капчи")])

    async def test_falls_back_on_recognizer_error(self) -> None:
        manual_calls: list[tuple[str, str | None]] = []

        def broken(path: str) -> str | None:
            raise RuntimeError("boom")

        async def manual(path: str, error: str | None = None) -> str:
            manual_calls.append((path, error))
            return "5678"

        prompt = create_auto_captcha_prompt(
            manual_prompt=manual,
            recognizer=broken,
            output=lambda text: None,
        )
        code = await prompt("captcha.jpg", None)

        self.assertEqual(code, "5678")
        self.assertEqual(manual_calls, [("captcha.jpg", None)])


class AutoCaptchaFlowTests(unittest.IsolatedAsyncioTestCase):
    async def _submit(self, server: FakeWaterServer, prompt: CaptchaPrompt) -> SubmitResult:
        client = AsyncHttpClient(
            WATER_BASE_URL,
            transport=httpx.MockTransport(server.handler),
        )
        provider = WaterProvider(ACCOUNT, FLAT, client, captcha_prompt=prompt)
        readings = {
            MeterKind.HOT_WATER: ReadingValue(MeterKind.HOT_WATER, Decimal("484"), "484"),
            MeterKind.COLD_WATER: ReadingValue(MeterKind.COLD_WATER, Decimal("398"), "398"),
        }
        try:
            return await provider.submit(readings)
        finally:
            await client.aclose()

    async def test_auto_recognized_code_is_submitted_without_manual_input(self) -> None:
        server = FakeWaterServer(captcha_bytes=CAPTCHA_FIXTURE.read_bytes())
        manual_calls: list[tuple[str, str | None]] = []
        output: list[str] = []

        async def manual(path: str, error: str | None = None) -> str:
            manual_calls.append((path, error))
            return "0000"

        prompt = create_auto_captcha_prompt(manual_prompt=manual, output=output.append)
        result = await self._submit(server, prompt)

        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(manual_calls, [])
        save_requests = [
            request
            for request in server.requests
            if request.method == "POST"
            and request.url.path == "/page.php"
            and form_data(request).get("action") == "SaveStatements"
        ]
        self.assertEqual(len(save_requests), 1)
        self.assertEqual(form_data(save_requests[0])["vpb_captcha_code"], "2866")
        self.assertTrue(any("2866" in line for line in output))

    async def test_falls_back_to_manual_prompt_when_not_recognized(self) -> None:
        server = FakeWaterServer()
        manual = RecordingPrompt(["8888"])
        output: list[str] = []

        prompt = create_auto_captcha_prompt(manual_prompt=manual, output=output.append)
        result = await self._submit(server, prompt)

        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(len(manual.calls), 1)
        self.assertIsNone(manual.calls[0][1])
        save_requests = [
            request
            for request in server.requests
            if request.method == "POST"
            and request.url.path == "/page.php"
            and form_data(request).get("action") == "SaveStatements"
        ]
        self.assertEqual(len(save_requests), 1)
        self.assertEqual(form_data(save_requests[0])["vpb_captcha_code"], "8888")
        self.assertFalse(any("распознана автоматически" in line for line in output))

    async def test_wrong_auto_captcha_retries_without_losing_readings(self) -> None:
        server = FakeWaterServer(
            captcha_bytes=CAPTCHA_FIXTURE.read_bytes(),
            save_responses=["Неверный код капчи", "Показания успешно переданы!"],
        )
        manual_calls: list[tuple[str, str | None]] = []
        output: list[str] = []

        async def manual(path: str, error: str | None = None) -> str:
            manual_calls.append((path, error))
            return "0000"

        prompt = create_auto_captcha_prompt(manual_prompt=manual, output=output.append)
        result = await self._submit(server, prompt)

        self.assertEqual(result.status, SubmitStatus.SUCCESS)
        self.assertEqual(manual_calls, [])
        self.assertEqual(server.captcha_requests, 2)
        self.assertEqual(server.save_attempts, 2)
        save_requests = [
            request
            for request in server.requests
            if request.method == "POST"
            and request.url.path == "/page.php"
            and form_data(request).get("action") == "SaveStatements"
        ]
        self.assertEqual(len(save_requests), 2)
        for request in save_requests:
            data = form_data(request)
            self.assertEqual(data["sch_1110062_num_2"], "484")
            self.assertEqual(data["sch_1110061_num_1"], "398")
            self.assertEqual(data["vpb_captcha_code"], "2866")
        self.assertTrue(any("Неверный код" in line for line in output))


if __name__ == "__main__":
    unittest.main()
