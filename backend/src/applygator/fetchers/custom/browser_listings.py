"""Reusable CSS-selector-driven browser fetcher for JS-rendered custom career pages."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser, LexborNode

from applygator.core.browser import BrowserBackend, PlaywrightBrowserBackend, WaitUntil
from applygator.core.config import CompanyConfig
from applygator.core.html import html_to_text
from applygator.core.schemas import FetchOutcome, FetchStats, RawJob
from applygator.fetchers.ats._utils import normalize_workplace_type
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher

logger = logging.getLogger(__name__)

_VALID_WAIT_UNTIL = frozenset({"commit", "domcontentloaded", "load", "networkidle"})
_LOCATION_SPLIT_RE = re.compile(r"\s*[;|]\s*")


@dataclass(frozen=True)
class _SelectorConfig:
    """CSS selector configuration extracted from `CompanyConfig.config`."""

    item_selector: str = "[data-job-id], .job-card, .job-listing"
    title_selector: str = ".job-title, h2, h3, a"
    link_selector: str = "a[href]"
    location_selector: str | None = ".job-location, [data-job-location]"
    department_selector: str | None = ".job-department, [data-job-department]"
    employment_type_selector: str | None = ".job-employment-type, [data-employment-type]"
    work_type_selector: str | None = ".job-work-type, [data-work-type]"
    description_selector: str | None = ".job-description, [data-job-description]"
    posted_date_selector: str | None = "time[datetime], .job-posted-date, [data-posted-date]"
    id_attribute: str = "data-job-id"
    detail_description_selector: str | None = (
        ".job-detail-description, [data-job-detail], main, article"
    )

    @classmethod
    def from_company_config(cls, raw: dict[str, Any]) -> _SelectorConfig:
        def _str_or_default(key: str, default: str) -> str:
            val = raw.get(key)
            return val.strip() if isinstance(val, str) and val.strip() else default

        def _opt_str(key: str, default: str | None) -> str | None:
            if key not in raw:
                return default
            val = raw[key]
            if val is None:
                return None
            if isinstance(val, str):
                cleaned = val.strip()
                return cleaned or None
            return default

        return cls(
            item_selector=_str_or_default("item_selector", cls.item_selector),
            title_selector=_str_or_default("title_selector", cls.title_selector),
            link_selector=_str_or_default("link_selector", cls.link_selector),
            location_selector=_opt_str("location_selector", cls.location_selector),
            department_selector=_opt_str("department_selector", cls.department_selector),
            employment_type_selector=_opt_str(
                "employment_type_selector", cls.employment_type_selector
            ),
            work_type_selector=_opt_str("work_type_selector", cls.work_type_selector),
            description_selector=_opt_str("description_selector", cls.description_selector),
            posted_date_selector=_opt_str("posted_date_selector", cls.posted_date_selector),
            id_attribute=_str_or_default("id_attribute", cls.id_attribute),
            detail_description_selector=_opt_str(
                "detail_description_selector", cls.detail_description_selector
            ),
        )


def _is_valid_http_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _origin(url: str | None) -> tuple[str, str] | None:
    if not url:
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    return (parsed.scheme.lower(), parsed.hostname.lower())


def _node_text(node: LexborNode | None) -> str | None:
    if node is None:
        return None
    raw_html = node.html
    text = html_to_text(raw_html or "", collapse_whitespace=True)
    return text or None


def _node_rich_text(node: LexborNode | None) -> str:
    if node is None:
        return ""
    raw_html = node.html
    return html_to_text(raw_html or "", collapse_whitespace=False)


def _parse_utc_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    normalized = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _parse_locations(raw: str | None) -> tuple[list[str], str | None]:
    if not raw:
        return [], None
    seen: set[str] = set()
    locations: list[str] = []
    for part in _LOCATION_SPLIT_RE.split(raw):
        cleaned = " ".join(part.split()).strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            locations.append(cleaned)
    display = "; ".join(locations) if locations else None
    return locations, display


def _extract_href(card: LexborNode, link_selector: str) -> str | None:
    card_href = card.attributes.get("href")
    if isinstance(card_href, str) and card_href.strip():
        return card_href.strip()
    link_node = card.css_first(link_selector)
    if link_node is None:
        return None
    href = link_node.attributes.get("href")
    if isinstance(href, str) and href.strip():
        return href.strip()
    return None


def _extract_job_id(card: LexborNode, link_selector: str, id_attribute: str) -> str | None:
    raw_id = card.attributes.get(id_attribute)
    if isinstance(raw_id, str) and raw_id.strip():
        return raw_id.strip()
    link_node = card.css_first(link_selector)
    if link_node is not None:
        link_id = link_node.attributes.get(id_attribute)
        if isinstance(link_id, str) and link_id.strip():
            return link_id.strip()
    return None


def _parse_listings_html(
    html: str,
    *,
    base_url: str,
    selectors: _SelectorConfig,
) -> list[RawJob]:
    """Parse rendered career page HTML into deduplicated `RawJob` records."""
    tree = LexborHTMLParser(html)
    jobs: list[RawJob] = []
    seen_keys: set[str] = set()

    for card in tree.css(selectors.item_selector):
        title = _node_text(card.css_first(selectors.title_selector))
        if not title:
            continue

        href = _extract_href(card, selectors.link_selector)
        if not href:
            continue
        canonical_url = urljoin(base_url, href)
        if not _is_valid_http_url(canonical_url):
            continue

        external_job_id = _extract_job_id(card, selectors.link_selector, selectors.id_attribute)
        dedupe_key = external_job_id or canonical_url
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)

        raw_location = (
            _node_text(card.css_first(selectors.location_selector))
            if selectors.location_selector
            else None
        )
        locations, location = _parse_locations(raw_location)

        department = (
            _node_text(card.css_first(selectors.department_selector))
            if selectors.department_selector
            else None
        )
        employment_type = (
            _node_text(card.css_first(selectors.employment_type_selector))
            if selectors.employment_type_selector
            else None
        )
        work_type_hint = (
            _node_text(card.css_first(selectors.work_type_selector))
            if selectors.work_type_selector
            else None
        )
        workplace_type = normalize_workplace_type(work_type_hint)
        raw_description = (
            _node_rich_text(card.css_first(selectors.description_selector))
            if selectors.description_selector
            else ""
        )

        posted_date: datetime | None = None
        if selectors.posted_date_selector:
            date_node = card.css_first(selectors.posted_date_selector)
            if date_node is not None:
                dt_attr = date_node.attributes.get("datetime")
                posted_date = _parse_utc_date(
                    dt_attr if isinstance(dt_attr, str) else None
                ) or _parse_utc_date(_node_text(date_node))

        jobs.append(
            RawJob(
                external_job_id=external_job_id,
                canonical_url=canonical_url,
                title=title,
                raw_description=raw_description,
                location=location,
                locations=locations,
                department=department,
                employment_type=employment_type,
                workplace_type=workplace_type,
                work_type_hint=work_type_hint,
                posted_date=posted_date,
            )
        )

    return jobs


def _parse_detail_description(html: str, selector: str | None) -> str:
    """Extract clean plain-text job description from a rendered detail page."""
    tree = LexborHTMLParser(html)
    if selector:
        node = tree.css_first(selector)
        if node is not None:
            text = _node_rich_text(node)
            if text:
                return text
    return html_to_text(html, collapse_whitespace=False)


def _extract_wait_until(raw_config: dict[str, Any]) -> WaitUntil | None:
    raw = raw_config.get("wait_until")
    if isinstance(raw, str) and raw in _VALID_WAIT_UNTIL:
        return cast(WaitUntil, raw)
    return None


def _extract_timeout_ms(raw_config: dict[str, Any]) -> int | None:
    raw = raw_config.get("timeout_ms")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    return None


@register_fetcher("custom_browser")
class CustomBrowserFetcher(BaseFetcher):
    """Stateless CSS-selector fetcher for JS-rendered custom career pages."""

    def __init__(self, browser_backend: BrowserBackend | None = None) -> None:
        self._browser_backend = browser_backend

    async def _fetch_with_backend(
        self,
        backend: BrowserBackend,
        company: CompanyConfig,
        selectors: _SelectorConfig,
    ) -> tuple[list[RawJob], int]:
        wait_for_selector = company.config.get("wait_for_selector")
        selector_arg = (
            wait_for_selector.strip()
            if isinstance(wait_for_selector, str) and wait_for_selector.strip()
            else None
        )
        timeout_ms = _extract_timeout_ms(company.config)
        wait_until = _extract_wait_until(company.config)

        base_url_cfg = company.config.get("base_url")
        base_url = (
            base_url_cfg.strip()
            if isinstance(base_url_cfg, str) and _is_valid_http_url(base_url_cfg)
            else company.careers_url
        )

        listing_html = await backend.fetch_html(
            company.careers_url,
            wait_for_selector=selector_arg,
            timeout_ms=timeout_ms,
            wait_until=wait_until,
        )
        pages_fetched = 1

        jobs = await asyncio.to_thread(
            _parse_listings_html,
            listing_html,
            base_url=base_url,
            selectors=selectors,
        )

        if bool(company.config.get("fetch_detail_pages")) and jobs:
            detail_wait = company.config.get("detail_wait_for_selector")
            detail_wait_arg = (
                detail_wait.strip()
                if isinstance(detail_wait, str) and detail_wait.strip()
                else None
            )
            allow_cross_origin = bool(company.config.get("allow_cross_origin_details", False))
            allowed_origins = {
                origin
                for origin in (_origin(base_url), _origin(company.careers_url))
                if origin is not None
            }

            async def _fetch_detail(job: RawJob) -> tuple[RawJob, int]:
                if not allow_cross_origin and _origin(job.canonical_url) not in allowed_origins:
                    logger.warning(
                        "Skipping cross-origin detail URL for %s: %s",
                        company.id,
                        job.canonical_url,
                    )
                    return job, 0
                try:
                    detail_html = await backend.fetch_html(
                        job.canonical_url,
                        wait_for_selector=detail_wait_arg,
                        timeout_ms=timeout_ms,
                        wait_until=wait_until,
                    )
                    detail_text = await asyncio.to_thread(
                        _parse_detail_description,
                        detail_html,
                        selectors.detail_description_selector,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "Detail page fetch failed for %s (%s): %s",
                        company.id,
                        job.canonical_url,
                        exc,
                    )
                    return job, 0
                if detail_text:
                    job = job.model_copy(update={"raw_description": detail_text})
                return job, 1

            detail_results = await asyncio.gather(*(_fetch_detail(job) for job in jobs))
            jobs = [updated_job for updated_job, _ in detail_results]
            pages_fetched += sum(fetched for _, fetched in detail_results)

        return jobs, pages_fetched

    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        started = time.perf_counter()
        pages_fetched = 0

        if not _is_valid_http_url(company.careers_url):
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(pages_fetched=0, jobs_found=0, duration_ms=elapsed_ms),
                error=f"Invalid careers_url for {company.id}: {company.careers_url!r}",
            )

        selectors = _SelectorConfig.from_company_config(company.config)

        try:
            if self._browser_backend is not None:
                jobs, pages_fetched = await self._fetch_with_backend(
                    self._browser_backend, company, selectors
                )
            else:
                async with PlaywrightBrowserBackend() as backend:
                    jobs, pages_fetched = await self._fetch_with_backend(
                        backend, company, selectors
                    )

            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=jobs,
                stats=FetchStats(
                    pages_fetched=pages_fetched,
                    jobs_found=len(jobs),
                    duration_ms=elapsed_ms,
                ),
                error=None,
            )
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(
                    pages_fetched=pages_fetched,
                    jobs_found=0,
                    duration_ms=elapsed_ms,
                ),
                error=f"Custom browser fetch failed for {company.id}: {exc}",
            )
