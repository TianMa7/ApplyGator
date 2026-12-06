"""Offline unit tests for HttpClient retry/backoff and post_json behavior."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from applygator.core.http import HttpClient


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        *,
        text: str = "",
        json_data: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.text = text
        self._json_data = json_data
        self.headers = headers or {}

    def json(self) -> Any:
        return self._json_data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


async def test_http_client_retries_429_respecting_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("applygator.core.http.asyncio.sleep", _fake_sleep)

    fake_session = AsyncMock()
    fake_session.get = AsyncMock(
        side_effect=[
            _FakeResponse(429, headers={"Retry-After": "1.5"}),
            _FakeResponse(200, json_data={"jobs": [{"id": "1"}]}),
        ]
    )

    client = HttpClient(max_retries=3, backoff_base=0.25)
    client._session = fake_session

    data = await client.get_json("https://boards-api.greenhouse.io/v1/boards/acme/jobs")
    assert data == {"jobs": [{"id": "1"}]}
    assert fake_session.get.await_count == 2
    assert sleeps == [1.5]


async def test_http_client_post_json_retries_5xx_with_exponential_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("applygator.core.http.asyncio.sleep", _fake_sleep)

    fake_session = AsyncMock()
    fake_session.post = AsyncMock(
        side_effect=[
            _FakeResponse(502),
            _FakeResponse(503),
            _FakeResponse(200, json_data={"total": 2, "jobPostings": []}),
        ]
    )

    client = HttpClient(max_retries=3, backoff_base=0.5)
    client._session = fake_session

    payload = {"limit": 20, "offset": 0}
    data = await client.post_json("https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/jobs", payload)
    assert data == {"total": 2, "jobPostings": []}
    assert fake_session.post.await_count == 3
    assert fake_session.post.call_args.kwargs["json"] == payload
    assert sleeps == [0.5, 1.0]


async def test_http_client_does_not_retry_404_and_raises_after_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("applygator.core.http.asyncio.sleep", _fake_sleep)

    fake_session = AsyncMock()
    fake_session.get = AsyncMock(return_value=_FakeResponse(404))

    client = HttpClient(max_retries=2, backoff_base=0.1)
    client._session = fake_session

    with pytest.raises(RuntimeError, match="HTTP 404"):
        await client.get_text("https://example.com/missing")
    assert fake_session.get.await_count == 1
    assert sleeps == []

    # Exhausting 500 retries raises on final attempt
    fake_session.get = AsyncMock(return_value=_FakeResponse(500))
    with pytest.raises(RuntimeError, match="HTTP 500"):
        await client.get_text("https://example.com/error")
    assert fake_session.get.await_count == 3
    assert sleeps == [0.1, 0.2]


async def test_http_client_fails_fast_when_retry_after_exceeds_max(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("applygator.core.http.asyncio.sleep", _fake_sleep)

    fake_session = AsyncMock()
    fake_session.get = AsyncMock(
        return_value=_FakeResponse(429, headers={"Retry-After": "3600"})
    )

    client = HttpClient(max_retries=3, backoff_base=0.5, max_retry_after=60.0)
    client._session = fake_session

    with pytest.raises(RuntimeError, match="HTTP 429"):
        await client.get_json("https://example.com/rate-limited")
    assert fake_session.get.await_count == 1
    assert sleeps == []


async def test_http_client_retries_transient_transport_errors_with_capped_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    sleeps: list[float] = []

    async def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("applygator.core.http.asyncio.sleep", _fake_sleep)

    fake_session = AsyncMock()
    fake_session.get = AsyncMock(
        side_effect=[
            ConnectionError("reset by peer"),
            TimeoutError("read timed out"),
            _FakeResponse(200, text="ok"),
        ]
    )

    client = HttpClient(max_retries=3, backoff_base=2.0, max_retry_after=3.0)
    client._session = fake_session

    text = await client.get_text("https://example.com/flaky")
    assert text == "ok"
    assert fake_session.get.await_count == 3
    assert sleeps == [2.0, 3.0]

    # CancelledError must propagate immediately without retrying
    sleeps.clear()
    fake_session.get = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await client.get_text("https://example.com/cancelled")
    assert fake_session.get.await_count == 1
    assert sleeps == []
