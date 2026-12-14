"""Асинхронный HTTP-клиент."""

from __future__ import annotations

import ssl
from collections.abc import Mapping
from types import TracebackType
from typing import Self

import httpx

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=15.0)
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6",
}


class HttpError(Exception):
    """Ошибка сетевого запроса или HTTP-ответа."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AsyncHttpClient:
    """Обёртка над httpx.AsyncClient с cookie-сессией и таймаутами."""

    def __init__(
        self,
        base_url: str = "",
        *,
        headers: Mapping[str, str] | None = None,
        timeout: httpx.Timeout | float = DEFAULT_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
        follow_redirects: bool = True,
        verify: ssl.SSLContext | bool | None = None,
    ) -> None:
        merged_headers = dict(DEFAULT_HEADERS)
        if headers:
            merged_headers.update(headers)
        if verify is None:
            verify = ssl.create_default_context()
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers=merged_headers,
            timeout=timeout,
            transport=transport,
            follow_redirects=follow_redirects,
            verify=verify,
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        try:
            response = await self._client.request(
                method,
                url,
                params=params,
                data=data,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise HttpError(f"Таймаут запроса к {url}") from exc
        except httpx.HTTPError as exc:
            raise HttpError(f"Сетевая ошибка при запросе к {url}: {exc}") from exc
        if response.status_code >= 400:
            raise HttpError(
                f"HTTP {response.status_code} от {url}",
                status_code=response.status_code,
            )
        return response

    async def get_text(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        response = await self._request("GET", url, params=params, headers=headers)
        return response.text

    async def get_bytes(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> bytes:
        response = await self._request("GET", url, params=params, headers=headers)
        return response.content

    async def post_form_text(
        self,
        url: str,
        data: Mapping[str, str],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        response = await self._request("POST", url, data=data, headers=headers)
        return response.text

    async def post_form_json(
        self,
        url: str,
        data: Mapping[str, str],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> object:
        response = await self._request("POST", url, data=data, headers=headers)
        try:
            return response.json()
        except ValueError as exc:
            raise HttpError(f"Некорректный JSON в ответе от {url}") from exc

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()
