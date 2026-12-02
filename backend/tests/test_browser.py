"""Offline unit tests for BrowserBackend and PlaywrightBrowserBackend."""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
from dataclasses import dataclass, field
from typing import Any

import pytest
from applygator.core.browser import BrowserBackend, PlaywrightBrowserBackend


@dataclass
class _FakePage:
    url_to_html: dict[str, str]
    fail_on_goto: Exception | None = None
    fail_on_wait: Exception | None = None
    delay_seconds: float = 0.0
    on_enter: Any = None
    on_exit: Any = None
    closed: bool = False
    goto_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    wait_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    _current_url: str = ""

    async def goto(self, url: str, **kwargs: Any) -> None:
        self.goto_calls.append((url, kwargs))
        self._current_url = url
        if self.on_enter is not None:
            self.on_enter()
        try:
            if self.delay_seconds > 0:
                await asyncio.sleep(self.delay_seconds)
            if self.fail_on_goto is not None:
                raise self.fail_on_goto
        finally:
            if self.on_exit is not None:
                self.on_exit()

    async def wait_for_selector(self, selector: str, **kwargs: Any) -> None:
        self.wait_calls.append((selector, kwargs))
        if self.fail_on_wait is not None:
            raise self.fail_on_wait

    async def content(self) -> str:
        return self.url_to_html.get(self._current_url, "<html><body>ok</body></html>")

    async def close(self) -> None:
        self.closed = True


@dataclass
class _FakeContext:
    page_factory: Any
    closed: bool = False
    pages: list[_FakePage] = field(default_factory=list)

    async def new_page(self) -> _FakePage:
        page = self.page_factory()
        self.pages.append(page)
        return page

    async def close(self) -> None:
        self.closed = True


@dataclass
class _FakeBrowser:
    context_factory: Any
    connected: bool = True
    closed: bool = False
    contexts: list[_FakeContext] = field(default_factory=list)

    def is_connected(self) -> bool:
        return self.connected and not self.closed

    async def new_context(self) -> _FakeContext:
        ctx = self.context_factory()
        self.contexts.append(ctx)
        return ctx

    async def close(self) -> None:
        self.closed = True
        self.connected = False


class _FakeChromium:
    def __init__(self, browser_factory: Any) -> None:
        self._browser_factory = browser_factory
        self.launch_calls: list[dict[str, Any]] = []
        self.browsers: list[_FakeBrowser] = []

    async def launch(self, **kwargs: Any) -> _FakeBrowser:
        self.launch_calls.append(kwargs)
        browser = self._browser_factory()
        self.browsers.append(browser)
        return browser


class _FakePlaywright:
    def __init__(self, browser_factory: Any) -> None:
        self.chromium = _FakeChromium(browser_factory)
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakePlaywrightManager:
    def __init__(self, playwright_factory: Any) -> None:
        self._playwright_factory = playwright_factory
        self.start_count = 0
        self.instances: list[_FakePlaywright] = []

    async def start(self) -> _FakePlaywright:
        self.start_count += 1
        pw = self._playwright_factory()
        self.instances.append(pw)
        return pw


def _install_fake_playwright(
    monkeypatch: pytest.MonkeyPatch,
    manager: _FakePlaywrightManager,
) -> None:
    pw_pkg = types.ModuleType("playwright")
    pw_async = types.ModuleType("playwright.async_api")
    pw_async.async_playwright = lambda: manager  # type: ignore[attr-defined]
    pw_pkg.async_api = pw_async  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", pw_pkg)
    monkeypatch.setitem(sys.modules, "playwright.async_api", pw_async)


def test_browser_backend_rejects_invalid_concurrency() -> None:
    with pytest.raises(ValueError, match="max_concurrency"):
        PlaywrightBrowserBackend(max_concurrency=0)


async def test_single_browser_reused_across_concurrent_fetches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    html_map = {
        f"https://example.com/page-{i}": f"<html><body>page {i}</body></html>"
        for i in range(6)
    }

    def make_page() -> _FakePage:
        return _FakePage(url_to_html=html_map, delay_seconds=0.01)

    def make_context() -> _FakeContext:
        return _FakeContext(page_factory=make_page)

    def make_browser() -> _FakeBrowser:
        return _FakeBrowser(context_factory=make_context)

    manager = _FakePlaywrightManager(lambda: _FakePlaywright(make_browser))
    _install_fake_playwright(monkeypatch, manager)

    async with PlaywrightBrowserBackend(max_concurrency=3) as backend:
        results = await asyncio.gather(
            *(backend.fetch_html(url) for url in html_map)
        )

        assert len(results) == 6
        assert manager.start_count == 1
        pw = manager.instances[0]
        assert len(pw.chromium.launch_calls) == 1
        browser = pw.chromium.browsers[0]
        assert len(browser.contexts) == 6
        assert all(ctx.closed for ctx in browser.contexts)
        assert all(page.closed for ctx in browser.contexts for page in ctx.pages)

    assert browser.closed is True
    assert pw.stopped is True


async def test_semaphore_bounds_concurrent_fetches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    in_flight = 0
    max_observed = 0

    def on_enter() -> None:
        nonlocal in_flight, max_observed
        in_flight += 1
        if in_flight > max_observed:
            max_observed = in_flight

    def on_exit() -> None:
        nonlocal in_flight
        in_flight -= 1

    def make_page() -> _FakePage:
        return _FakePage(
            url_to_html={},
            delay_seconds=0.02,
            on_enter=on_enter,
            on_exit=on_exit,
        )

    manager = _FakePlaywrightManager(
        lambda: _FakePlaywright(lambda: _FakeBrowser(lambda: _FakeContext(make_page)))
    )
    _install_fake_playwright(monkeypatch, manager)

    async with PlaywrightBrowserBackend(max_concurrency=2) as backend:
        await asyncio.gather(
            *(backend.fetch_html(f"https://example.com/job/{i}") for i in range(6))
        )

    assert max_observed == 2
    assert in_flight == 0


async def test_context_and_page_always_closed_on_navigation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_contexts: list[_FakeContext] = []

    def make_page() -> _FakePage:
        return _FakePage(
            url_to_html={},
            fail_on_goto=RuntimeError("net::ERR_CONNECTION_TIMED_OUT"),
        )

    def make_context() -> _FakeContext:
        ctx = _FakeContext(page_factory=make_page)
        created_contexts.append(ctx)
        return ctx

    manager = _FakePlaywrightManager(
        lambda: _FakePlaywright(lambda: _FakeBrowser(make_context))
    )
    _install_fake_playwright(monkeypatch, manager)

    async with PlaywrightBrowserBackend(max_concurrency=2) as backend:
        with pytest.raises(RuntimeError, match="ERR_CONNECTION_TIMED_OUT"):
            await backend.fetch_html("https://example.com/broken")

    assert len(created_contexts) == 1
    assert created_contexts[0].closed is True
    assert len(created_contexts[0].pages) == 1
    assert created_contexts[0].pages[0].closed is True


async def test_wait_for_selector_timeout_and_wait_until_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created_pages: list[_FakePage] = []

    def make_page() -> _FakePage:
        page = _FakePage(url_to_html={"https://example.com/jobs": "<main>jobs</main>"})
        created_pages.append(page)
        return page

    manager = _FakePlaywrightManager(
        lambda: _FakePlaywright(lambda: _FakeBrowser(lambda: _FakeContext(make_page)))
    )
    _install_fake_playwright(monkeypatch, manager)

    async with PlaywrightBrowserBackend(
        max_concurrency=1,
        default_timeout_ms=15_000,
        default_wait_until="domcontentloaded",
    ) as backend:
        html = await backend.fetch_html(
            "https://example.com/jobs",
            wait_for_selector=".job-card",
            timeout_ms=9_000,
            wait_until="load",
        )

    assert html == "<main>jobs</main>"
    assert len(created_pages) == 1
    assert created_pages[0].goto_calls == [
        ("https://example.com/jobs", {"wait_until": "load", "timeout": 9_000})
    ]
    assert created_pages[0].wait_calls == [(".job-card", {"timeout": 9_000})]


async def test_disconnected_browser_recovers_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browsers: list[_FakeBrowser] = []

    def make_browser() -> _FakeBrowser:
        b = _FakeBrowser(lambda: _FakeContext(lambda: _FakePage(url_to_html={})))
        browsers.append(b)
        return b

    manager = _FakePlaywrightManager(lambda: _FakePlaywright(make_browser))
    _install_fake_playwright(monkeypatch, manager)

    async with PlaywrightBrowserBackend(max_concurrency=2) as backend:
        await backend.fetch_html("https://example.com/1")
        assert len(browsers) == 1

        # Simulate Chromium process crash/disconnect
        browsers[0].connected = False

        await backend.fetch_html("https://example.com/2")
        assert len(browsers) == 2
        assert browsers[0].closed is True
        assert manager.instances[0].stopped is True
        assert browsers[1].is_connected() is True

    assert browsers[1].closed is True
    assert manager.instances[1].stopped is True


async def test_close_resets_state_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _FakePlaywrightManager(
        lambda: _FakePlaywright(
            lambda: _FakeBrowser(lambda: _FakeContext(lambda: _FakePage(url_to_html={})))
        )
    )
    _install_fake_playwright(monkeypatch, manager)

    backend = PlaywrightBrowserBackend(max_concurrency=2)
    # Closing before ever launching is a safe no-op
    await backend.close()
    assert manager.start_count == 0

    await backend.fetch_html("https://example.com/first")
    assert manager.start_count == 1

    await backend.close()
    await backend.close()
    assert manager.instances[0].stopped is True
    assert manager.instances[0].chromium.browsers[0].closed is True

    # Calling fetch_html after close lazily launches a fresh browser
    await backend.fetch_html("https://example.com/second")
    assert manager.start_count == 2
    await backend.close()


async def test_missing_playwright_raises_only_on_fetch_not_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)

    reloaded = importlib.reload(importlib.import_module("applygator.core.browser"))
    assert issubclass(reloaded.PlaywrightBrowserBackend, reloaded.BrowserBackend)

    backend: BrowserBackend = reloaded.PlaywrightBrowserBackend()
    with pytest.raises(RuntimeError, match="Playwright is not installed"):
        await backend.fetch_html("https://example.com/careers")
