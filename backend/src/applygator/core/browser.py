"""Bounded browser backend interface for JS-rendered career pages."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod


class BrowserBackend(ABC):
    """Abstract browser backend guarded by a shared concurrency semaphore."""

    def __init__(self, max_concurrency: int = 2) -> None:
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def fetch_html(self, url: str) -> str:
        """Fetch rendered HTML while respecting the shared semaphore."""
        async with self._semaphore:
            return await self._fetch_html_impl(url)

    @abstractmethod
    async def _fetch_html_impl(self, url: str) -> str:
        """Concrete implementation to render and return page HTML."""


class PlaywrightBrowserBackend(BrowserBackend):
    """Playwright-backed browser fetcher (requires optional `browser` extra)."""

    async def _fetch_html_impl(self, url: str) -> str:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "Playwright is not installed. Install with the `browser` extra "
                "(e.g. `uv sync --extra browser`)."
            ) from exc

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.goto(url, wait_until="networkidle")
                return await page.content()
            finally:
                await browser.close()
