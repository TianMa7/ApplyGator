"""Bounded browser backend interface for JS-rendered career pages."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from abc import ABC, abstractmethod
from types import TracebackType
from typing import Any, Literal, Self
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

WaitUntil = Literal["commit", "domcontentloaded", "load", "networkidle"]

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only for globally routable public IP addresses."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


async def _is_public_url(url: str) -> bool:
    """Validate that a URL uses http(s) and resolves exclusively to public IPs."""
    if not url or not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    raw_host = parsed.hostname
    if not raw_host:
        return False

    hostname = raw_host.rstrip(".").lower()
    if not hostname or hostname == "localhost" or hostname.endswith(_BLOCKED_HOST_SUFFIXES):
        return False

    try:
        ip = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        ip = None

    if ip is not None:
        return _is_public_ip(ip)

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        addr_infos = await asyncio.to_thread(
            socket.getaddrinfo,
            hostname,
            port,
            type=socket.SOCK_STREAM,
        )
    except OSError:
        return False

    if not addr_infos:
        return False

    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            return False
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            return False
        if not _is_public_ip(resolved_ip):
            return False

    return True


async def validate_public_http_url(url: str) -> None:
    """Raise ValueError if `url` is not a public http(s) URL."""
    if not await _is_public_url(url):
        raise ValueError(f"Blocked non-public URL: {url}")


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
        await validate_public_http_url(url)
        browser = await self._ensure_browser()
        effective_timeout = self._default_timeout_ms if timeout_ms is None else timeout_ms
        effective_wait_until = (
            self._default_wait_until if wait_until is None else wait_until
        )

        context = await browser.new_context()
        page: Any = None
        try:
            if hasattr(context, "route"):

                async def _route_handler(route: Any) -> None:
                    req_url = getattr(getattr(route, "request", None), "url", "")
                    if not isinstance(req_url, str) or not await _is_public_url(req_url):
                        logger.warning(
                            "Aborting blocked browser request to non-public URL: %s",
                            req_url,
                        )
                        await route.abort()
                        return
                    await route.continue_()

                await context.route("**/*", _route_handler)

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
