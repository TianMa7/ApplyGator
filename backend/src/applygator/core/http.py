"""Async HTTP client wrapping curl_cffi with browser TLS impersonation and retries."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from types import TracebackType
from typing import Any

from curl_cffi.requests import AsyncSession

_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def _parse_retry_after(header_value: str | None) -> float | None:
    """Parse HTTP Retry-After header (delta-seconds or HTTP-date) into seconds."""
    if not header_value:
        return None
    stripped = header_value.strip()
    try:
        return max(0.0, float(stripped))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(stripped)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (dt - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError):
        return None


def _get_header_ci(headers: Any, name: str) -> str | None:
    """Case-insensitive lookup for a response header value."""
    if headers is None:
        return None
    target = name.lower()
    if hasattr(headers, "items"):
        for key, value in headers.items():
            if str(key).lower() == target:
                return str(value)
    return None


class HttpClient:
    """Thin async wrapper around curl_cffi AsyncSession with retry/backoff.

    Lets curl_cffi manage User-Agent and sec-ch-ua* headers for the impersonated
    browser fingerprint.
    """

    def __init__(
        self,
        timeout: float = 30.0,
        impersonate: str = "chrome",
        max_retries: int = 3,
        backoff_base: float = 0.5,
        max_retry_after: float = 60.0,
    ) -> None:
        self._timeout = timeout
        self._impersonate = impersonate
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._max_retry_after = max(0.0, max_retry_after)
        self._session: AsyncSession | None = None

    async def __aenter__(self) -> HttpClient:
        self._session = AsyncSession(
            impersonate=self._impersonate,
            timeout=self._timeout,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        if self._session is None:
            raise RuntimeError("HttpClient must be used as an async context manager")

        session_method = getattr(self._session, method.lower())
        for attempt in range(self._max_retries + 1):
            try:
                resp = await session_method(url, **kwargs)
            except asyncio.CancelledError:
                raise
            except Exception:
                if attempt < self._max_retries:
                    delay = min(self._backoff_base * (2**attempt), self._max_retry_after)
                    await asyncio.sleep(delay)
                    continue
                raise

            status = getattr(resp, "status_code", 200)
            is_retryable = status in _RETRYABLE_STATUS_CODES or (500 <= status < 600)
            if is_retryable and attempt < self._max_retries:
                retry_after = _parse_retry_after(
                    _get_header_ci(getattr(resp, "headers", None), "Retry-After")
                )
                if retry_after is not None:
                    if retry_after > self._max_retry_after:
                        resp.raise_for_status()
                        return resp
                    delay = min(retry_after, self._max_retry_after)
                else:
                    delay = min(self._backoff_base * (2**attempt), self._max_retry_after)
                await asyncio.sleep(delay)
                continue
            resp.raise_for_status()
            return resp

        raise RuntimeError("Unreachable retry loop exit")

    async def get_text(self, url: str, **kwargs: Any) -> str:
        """Fetch URL via GET and return response text."""
        resp = await self._request("GET", url, **kwargs)
        return str(resp.text)

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        """Fetch URL via GET and return parsed JSON."""
        resp = await self._request("GET", url, **kwargs)
        return resp.json()

    async def post_json(
        self,
        url: str,
        json_body: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        """Send JSON payload via POST and return parsed JSON response."""
        if json_body is not None:
            kwargs.setdefault("json", json_body)
        resp = await self._request("POST", url, **kwargs)
        return resp.json()
