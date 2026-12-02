"""Bounded browser backend interface for JS-rendered career pages."""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from types import TracebackType
from typing import Any, Literal, Self

logger = logging.getLogger(__name__)

WaitUntil = Literal["commit", "domcontentloaded", "load", "networkidle"]


class BrowserBackend(ABC):
    """Abstract browser backend guarded by a shared concurrency semaphore."""

    def __init__(self, max_concurrency: int = 2) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1")
        self._max_concurrency = max_concurrency
        self._semaphore = asyncio.Semaphore(max_concurrency)

    @property
    def max_concurrency(self) -> int:
        """Maximum number of concurrent page fetches allowed."""
        return self._max_concurrency

    async def fetch_html(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        timeout_ms: int | None = None,
        wait_until: WaitUntil | None = None,
    ) -> str:
        """Fetch rendered HTML while respecting the shared semaphore."""
        async with self._semaphore:
            return await self._fetch_html_impl(
                url,
                wait_for_selector=wait_for_selector,
                timeout_ms=timeout_ms,
                wait_until=wait_until,
            )

    @abstractmethod
    async def _fetch_html_impl(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        timeout_ms: int | None = None,
        wait_until: WaitUntil | None = None,
    ) -> str:
        """Concrete implementation to render and return page HTML."""

    async def close(self) -> None:
        """Release any underlying browser resources."""
        return None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()


class PlaywrightBrowserBackend(BrowserBackend):
    """Reusable Playwright-backed browser fetcher (requires optional `browser` extra).

    Lazily launches a single Chromium `Browser` instance shared across fetches,
    isolating each fetch in its own fresh `BrowserContext` and `Page`.
    """

    def __init__(
        self,
        max_concurrency: int = 2,
        *,
        headless: bool = True,
        default_timeout_ms: int = 30_000,
        default_wait_until: WaitUntil = "networkidle",
    ) -> None:
        super().__init__(max_concurrency=max_concurrency)
        self._headless = headless
        self._default_timeout_ms = default_timeout_ms
        self._default_wait_until: WaitUntil = default_wait_until
        self._lock = asyncio.Lock()
        self._playwright: Any = None
        self._browser: Any = None

    async def _ensure_browser(self) -> Any:
        """Return the active Chromium browser, launching or recovering if needed."""
        async with self._lock:
            if self._browser is not None:
                is_connected = getattr(self._browser, "is_connected", None)
                if not callable(is_connected) or is_connected():
                    return self._browser
                logger.warning("Playwright browser disconnected; relaunching Chromium.")
                await self._close_unlocked()

            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise RuntimeError(
                    "Playwright is not installed. Install with the `browser` extra "
                    "(e.g. `uv sync --extra browser`)."
                ) from exc

            pw = await async_playwright().start()
            try:
                browser = await pw.chromium.launch(headless=self._headless)
            except Exception:
                try:
                    await pw.stop()
                except Exception:
                    logger.debug("Failed to stop Playwright after launch error", exc_info=True)
                raise

            self._playwright = pw
            self._browser = browser
            return browser

    async def _fetch_html_impl(
        self,
        url: str,
        *,
        wait_for_selector: str | None = None,
        timeout_ms: int | None = None,
        wait_until: WaitUntil | None = None,
    ) -> str:
        browser = await self._ensure_browser()
        effective_timeout = self._default_timeout_ms if timeout_ms is None else timeout_ms
        effective_wait_until = (
            self._default_wait_until if wait_until is None else wait_until
        )

        context = await browser.new_context()
        page: Any = None
        try:
            page = await context.new_page()
            await page.goto(
                url,
                wait_until=effective_wait_until,
                timeout=effective_timeout,
            )
            if wait_for_selector:
                await page.wait_for_selector(
                    wait_for_selector,
                    timeout=effective_timeout,
                )
            return str(await page.content())
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    logger.debug("Failed to close Playwright page", exc_info=True)
            try:
                await context.close()
            except Exception:
                logger.debug("Failed to close Playwright context", exc_info=True)

    async def _close_unlocked(self) -> None:
        """Close browser and stop Playwright manager; caller must hold `self._lock`."""
        browser = self._browser
        playwright = self._playwright
        self._browser = None
        self._playwright = None

        if browser is not None:
            try:
                await browser.close()
            except Exception:
                logger.debug("Failed to close Playwright browser", exc_info=True)
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                logger.debug("Failed to stop Playwright manager", exc_info=True)

    async def close(self) -> None:
        """Cleanly shut down the shared Chromium browser and Playwright manager."""
        async with self._lock:
            await self._close_unlocked()
