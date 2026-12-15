"""Адаптер воды."""

from __future__ import annotations

import asyncio
import html as html_module
import os
import re
import tempfile
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from meter_readings.captcha import recognize_captcha
from meter_readings.http import AsyncHttpClient, HttpError
from meter_readings.models import (
    NUMBER_RE,
    MeterKind,
    PreviousReading,
    ProviderError,
    ReadingValue,
    Service,
    SubmitResult,
    SubmitStatus,
)
from meter_readings.providers.base import CaptchaPrompt

WATER_BASE_URL = "https://lk.wodoswet.ru/"
WATER_PAGE_URL = "/page.php?page=lk-counter-no-auth"
WATER_AJAX_URL = "/ajax.php"
WATER_FORM_ID = "sendCounters"
WATER_AJAX_HEADERS = {
    "Referer": "https://lk.wodoswet.ru/page.php?page=lk-counter-no-auth",
    "X-Requested-With": "XMLHttpRequest",
}
WATER_FORM_HEADERS = {
    "Referer": "https://lk.wodoswet.ru/page.php?page=lk-counter-no-auth",
}
MAX_CAPTCHA_ATTEMPTS = 3

CAPTCHA_ERROR_MARKERS = (
    "неверный код",
    "неправильный код",
    "ошибка капчи",
    "код с картинки невер",
    "invalid captcha",
    "captcha is invalid",
    "wrong captcha",
)
ERROR_MARKERS = (
    "отрицательный расход",
    "уже есть показания",
    "неверн",
    "неправильн",
    "ошибк",
    "некорректн",
    "не найден",
    "нельзя",
    "запрещен",
)
SUCCESS_MARKERS = (
    "показания успешно",
    "успешно переданы",
    "успешно приняты",
    "успешно внесены",
    "показания переданы",
    "показания приняты",
    "показания внесены",
    "показания сохранены",
    "данные успешно",
    "данные отправлены",
    "данные переданы",
    "данные внесены",
    "спасибо",
)


@dataclass(frozen=True)
class WaterForm:
    action_url: str
    hidden_fields: dict[str, str]
    meter_input_names: dict[MeterKind, str]
    previous: dict[MeterKind, PreviousReading]
    email: str | None
    captcha_url: str


class _WaterFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.form_attrs: dict[str, str] | None = None
        self.inputs: list[dict[str, str]] = []
        self.images: list[dict[str, str]] = []
        self.rows: list[list[tuple[str, list[dict[str, str]]]]] = []
        self._in_target_form = False
        self._row: list[tuple[str, list[dict[str, str]]]] | None = None
        self._cell_parts: list[str] | None = None
        self._cell_inputs: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        parsed = {name: value or "" for name, value in attrs}
        tag = tag.lower()
        if tag == "form":
            if parsed.get("id") == WATER_FORM_ID:
                self._in_target_form = True
                self.form_attrs = parsed
            return
        if not self._in_target_form:
            return
        if tag == "input":
            self.inputs.append(parsed)
            if self._cell_parts is not None:
                self._cell_inputs.append(parsed)
        elif tag == "img":
            self.images.append(parsed)
        elif tag == "tr":
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell_parts = []
            self._cell_inputs = []
        elif tag == "br" and self._cell_parts is not None:
            self._cell_parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_target_form and self._cell_parts is not None:
            self._cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "form":
            if self._in_target_form:
                self._in_target_form = False
            return
        if not self._in_target_form:
            return
        if tag == "td" and self._row is not None and self._cell_parts is not None:
            text = " ".join("".join(self._cell_parts).split())
            self._row.append((text, self._cell_inputs))
            self._cell_parts = None
            self._cell_inputs = []
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _detect_water_kind(service_name: str) -> MeterKind | None:
    normalized = service_name.lower()
    if "гвс" in normalized or "горяч" in normalized:
        return MeterKind.HOT_WATER
    if "холод" in normalized:
        return MeterKind.COLD_WATER
    return None


def _find_previous_value(
    cells: list[tuple[str, list[dict[str, str]]]], meter_cell_index: int
) -> str | None:
    if meter_cell_index <= 0:
        return None
    text = cells[meter_cell_index - 1][0]
    normalized = text.replace(",", ".").strip()
    if NUMBER_RE.fullmatch(normalized):
        return normalized
    return None


def parse_water_form(html: str, *, base_url: str = WATER_BASE_URL) -> WaterForm:
    parser = _WaterFormParser()
    parser.feed(html)
    if parser.form_attrs is None:
        raise ProviderError("В ответе сервиса воды не найдена форма передачи показаний.")

    action = parser.form_attrs.get("action", "").strip()
    action_url = urljoin(base_url, action) if action else urljoin(base_url, WATER_PAGE_URL)

    hidden_fields: dict[str, str] = {}
    email: str | None = None
    for attrs in parser.inputs:
        name = attrs.get("name", "").strip()
        if not name:
            continue
        input_type = attrs.get("type", "text").strip().lower()
        if input_type == "hidden":
            hidden_fields[name] = attrs.get("value", "")
        elif name == "email":
            value = attrs.get("value", "").strip()
            email = value or None

    meter_input_names: dict[MeterKind, str] = {}
    previous: dict[MeterKind, PreviousReading] = {}
    for row in parser.rows:
        meter_input: str | None = None
        meter_cell_index: int | None = None
        for index, (_text, inputs) in enumerate(row):
            for attrs in inputs:
                name = attrs.get("name", "").strip()
                input_type = attrs.get("type", "text").strip().lower()
                if name.startswith("sch_") and input_type != "hidden":
                    meter_input = name
                    meter_cell_index = index
                    break
            if meter_input is not None:
                break
        if meter_input is None or meter_cell_index is None:
            continue

        service_name = row[0][0] if row else ""
        kind = _detect_water_kind(service_name)
        if kind is None:
            raise ProviderError(f"Неизвестный счётчик воды: {service_name or 'без названия'}.")
        previous_text = _find_previous_value(row, meter_cell_index)
        if previous_text is None:
            raise ProviderError(
                f"В форме воды не найдено предыдущее показание для «{service_name}»."
            )
        if kind in meter_input_names:
            raise ProviderError("В форме воды найден дублирующийся счётчик воды.")
        try:
            previous_value = Decimal(previous_text)
        except InvalidOperation as exc:
            raise ProviderError(
                f"Некорректное предыдущее показание воды: {previous_text!r}."
            ) from exc
        meter_input_names[kind] = meter_input
        previous[kind] = PreviousReading(
            kind=kind,
            value=previous_value,
            text=previous_text,
        )

    if (
        MeterKind.HOT_WATER not in meter_input_names
        or MeterKind.COLD_WATER not in meter_input_names
    ):
        raise ProviderError("В форме воды не найдены оба счётчика (горячая и холодная вода).")

    captcha_url: str | None = None
    for attrs in parser.images:
        src = attrs.get("src", "").strip()
        if not src:
            continue
        if attrs.get("id") == "captchaimg" or "captcha" in src.lower():
            captcha_url = urljoin(base_url, src)
            break
    if captcha_url is None:
        raise ProviderError("В форме воды не найдено изображение капчи.")

    return WaterForm(
        action_url=action_url,
        hidden_fields=hidden_fields,
        meter_input_names=meter_input_names,
        previous=previous,
        email=email,
        captcha_url=captcha_url,
    )


STATIC_ALERT_MARKERS = (
    "если ваши текущие показания меньше",
    "уведомляем вас",
)


def _extract_alerts(text: str) -> str:
    alerts: list[str] = []
    for match in re.finditer(
        r'<div[^>]*class="[^"]*alert[^"]*"[^>]*>(.*?)</div>',
        text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        fragment = re.sub(r"<[^>]+>", " ", match.group(1))
        cleaned = " ".join(html_module.unescape(fragment).split())
        cleaned = cleaned.replace("Внимание!", "").replace("×", "").strip()
        if any(marker in cleaned.lower() for marker in STATIC_ALERT_MARKERS):
            continue
        if cleaned:
            alerts.append(cleaned)
    return " ".join(alerts)


def classify_water_response(
    text: str,
    hot: ReadingValue | None = None,
    cold: ReadingValue | None = None,
) -> tuple[str, str]:
    lower = text.lower()
    if any(marker in lower for marker in CAPTCHA_ERROR_MARKERS):
        return "captcha", "Неверный код капчи."

    alert_text = _extract_alerts(text)
    lower_alerts = alert_text.lower()
    duplicate_alert = "уже есть показания" in lower_alerts
    serious_errors = [marker for marker in ERROR_MARKERS if marker != "уже есть показания"]
    if any(marker in lower_alerts for marker in serious_errors):
        return "error", alert_text or "Сервис воды сообщил об ошибке."

    if hot is not None and cold is not None:
        try:
            form = parse_water_form(text)
        except ProviderError:
            form = None
        if form is not None:
            hot_ok = form.previous[MeterKind.HOT_WATER].value == hot.value
            cold_ok = form.previous[MeterKind.COLD_WATER].value == cold.value
            if hot_ok and cold_ok:
                if duplicate_alert:
                    return "success", "Показания воды за текущую дату уже переданы."
                return "success", "Показания воды переданы."
            if hot_ok != cold_ok:
                if alert_text:
                    return "error", alert_text
                accepted = "горячая вода" if hot_ok else "холодная вода"
                return "error", f"Сервис воды принял только часть показаний ({accepted})."

    if duplicate_alert:
        return "error", alert_text
    if any(marker in lower for marker in SUCCESS_MARKERS):
        return "success", "Показания воды переданы."
    if alert_text:
        return "error", alert_text
    return "error", "Сервис воды вернул неожиданный ответ."


def _open_image(path: str) -> bool:
    startfile = getattr(os, "startfile", None)
    if callable(startfile):
        try:
            startfile(path)
            return True
        except OSError:
            pass
    try:
        return webbrowser.open(Path(path).resolve().as_uri())
    except OSError:
        return False


def create_captcha_prompt(
    *,
    open_image: Callable[[str], bool] = _open_image,
    input_fn: Callable[[str], str] = input,
    output: Callable[[str], None] = print,
) -> CaptchaPrompt:
    async def prompt(image_path: str, error: str | None = None) -> str:
        if error:
            output(error)
        opened = await asyncio.to_thread(open_image, image_path)
        if not opened:
            output(f"Не удалось открыть изображение капчи. Файл: {image_path}")
        return (await asyncio.to_thread(input_fn, "Код с картинки: ")).strip()

    return prompt


def create_auto_captcha_prompt(
    *,
    manual_prompt: CaptchaPrompt | None = None,
    recognizer: Callable[[str], str | None] | None = None,
    output: Callable[[str], None] = print,
) -> CaptchaPrompt:
    manual = manual_prompt or create_captcha_prompt(output=output)
    recognize = recognizer or recognize_captcha

    async def prompt(image_path: str, error: str | None = None) -> str:
        try:
            code = await asyncio.to_thread(recognize, image_path)
        except Exception:
            code = None
        if code:
            if error:
                output(error)
            output(f"Капча распознана автоматически: {code}")
            return code
        return await manual(image_path, error)

    return prompt


def _write_temp_image(data: bytes) -> Path:
    with tempfile.NamedTemporaryFile(prefix="meter_captcha_", suffix=".jpg", delete=False) as file:
        file.write(data)
        return Path(file.name)


class WaterProvider:
    service = Service.WATER

    def __init__(
        self,
        account: str,
        flat: str,
        client: AsyncHttpClient,
        *,
        captcha_prompt: CaptchaPrompt | None = None,
    ) -> None:
        self._account = account
        self._flat = flat
        self._client = client
        self._captcha_prompt = captcha_prompt or create_captcha_prompt()

    async def _load_form(self) -> WaterForm:
        try:
            await self._client.get_text(WATER_PAGE_URL)
            payload = await self._client.post_form_json(
                WATER_AJAX_URL,
                {
                    "action": "checkFlatLS",
                    "ls": self._account,
                    "flat": self._flat,
                },
                headers=WATER_AJAX_HEADERS,
            )
            address = _parse_address(payload)
            html = await self._client.post_form_text(
                WATER_PAGE_URL,
                {
                    "action": "checkLS",
                    "LS": self._account,
                    "flat": self._flat,
                    "address": address,
                },
                headers=WATER_FORM_HEADERS,
            )
        except HttpError as exc:
            raise ProviderError(f"Не удалось получить форму воды: {exc}") from exc
        return parse_water_form(html, base_url=WATER_BASE_URL)

    async def fetch_last(self) -> dict[MeterKind, PreviousReading]:
        form = await self._load_form()
        return dict(form.previous)

    async def submit(self, readings: Mapping[MeterKind, ReadingValue]) -> SubmitResult:
        hot = readings.get(MeterKind.HOT_WATER)
        cold = readings.get(MeterKind.COLD_WATER)
        if hot is None or cold is None:
            return SubmitResult(
                service=self.service,
                status=SubmitStatus.ERROR,
                message="Для отправки воды нужны оба показания: горячая и холодная вода.",
            )
        try:
            form = await self._load_form()
        except ProviderError as exc:
            return SubmitResult(service=self.service, status=SubmitStatus.ERROR, message=str(exc))

        temp_paths: list[Path] = []
        last_error: str | None = None
        try:
            for attempt in range(1, MAX_CAPTCHA_ATTEMPTS + 1):
                try:
                    image = await self._client.get_bytes(
                        form.captcha_url,
                        params={"rand": str(attempt)},
                    )
                except HttpError as exc:
                    return SubmitResult(
                        service=self.service,
                        status=SubmitStatus.ERROR,
                        message=f"Не удалось получить капчу: {exc}",
                    )
                image_path = _write_temp_image(image)
                temp_paths.append(image_path)
                code = (await self._captcha_prompt(str(image_path), last_error)).strip()
                if not code:
                    return SubmitResult(
                        service=self.service,
                        status=SubmitStatus.ERROR,
                        message="Ввод кода капчи отменён.",
                    )

                data = self._build_submit_data(form, hot, cold, code)
                try:
                    response_text = await self._client.post_form_text(
                        form.action_url,
                        data,
                        headers=WATER_FORM_HEADERS,
                    )
                except HttpError as exc:
                    return SubmitResult(
                        service=self.service,
                        status=SubmitStatus.ERROR,
                        message=str(exc),
                    )

                outcome, message = classify_water_response(response_text, hot, cold)
                if outcome == "success":
                    return SubmitResult(
                        service=self.service,
                        status=SubmitStatus.SUCCESS,
                        message=message,
                    )
                if outcome == "captcha":
                    last_error = message or "Неверный код капчи."
                    if attempt < MAX_CAPTCHA_ATTEMPTS:
                        continue
                    return SubmitResult(
                        service=self.service,
                        status=SubmitStatus.ERROR,
                        message=f"{last_error} Попытки исчерпаны.",
                    )
                return SubmitResult(
                    service=self.service,
                    status=SubmitStatus.ERROR,
                    message=message,
                )
        finally:
            for path in temp_paths:
                path.unlink(missing_ok=True)

        return SubmitResult(
            service=self.service,
            status=SubmitStatus.ERROR,
            message="Не удалось отправить показания воды.",
        )

    def _build_submit_data(
        self,
        form: WaterForm,
        hot: ReadingValue,
        cold: ReadingValue,
        captcha_code: str,
    ) -> dict[str, str]:
        data = dict(form.hidden_fields)
        data.update(
            {
                "action": "SaveStatements",
                "LS": self._account,
                form.meter_input_names[MeterKind.HOT_WATER]: hot.text,
                form.meter_input_names[MeterKind.COLD_WATER]: cold.text,
                "mobile": "",
                "vpb_captcha_code": captcha_code,
            }
        )
        if form.email is not None:
            data["email"] = form.email
        return data


def _parse_address(payload: object) -> str:
    if not isinstance(payload, dict):
        raise ProviderError("Сервис воды вернул некорректный ответ проверки лицевого счёта.")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise ProviderError("Лицевой счёт или номер квартиры воды не найден.")
    address = result.get("АДРЕС")
    if not isinstance(address, str) or not address.strip():
        raise ProviderError("Сервис воды не вернул адрес.")
    return address.strip()
