"""Async HTTP client wrapping curl_cffi with browser TLS impersonation."""

from __future__ import annotations

from types import TracebackType
from typing import Any

from curl_cffi.requests import AsyncSession


class HttpClient:
    """Thin async wrapper around curl_cffi AsyncSession.

    Lets curl_cffi manage User-Agent and sec-ch-ua* headers for the impersonated
    browser fingerprint.
    """

    def __init__(self, timeout: float = 30.0, impersonate: str = "chrome") -> None:
        self._timeout = timeout
        self._impersonate = impersonate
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

    async def get_text(self, url: str, **kwargs: Any) -> str:
        """Fetch URL and return response text."""
        if self._session is None:
            raise RuntimeError("HttpClient must be used as an async context manager")
        resp = await self._session.get(url, **kwargs)
        resp.raise_for_status()
        return str(resp.text)

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        """Fetch URL and return parsed JSON."""
        if self._session is None:
            raise RuntimeError("HttpClient must be used as an async context manager")
        resp = await self._session.get(url, **kwargs)
        resp.raise_for_status()
        return resp.json()
