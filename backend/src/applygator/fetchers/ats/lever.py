"""Lever Postings API fetcher."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import urlencode, urlparse

from applygator.core.config import CompanyConfig
from applygator.core.html import html_to_text
from applygator.core.http import HttpClient
from applygator.core.schemas import FetchOutcome, FetchStats, RawJob
from applygator.fetchers.ats._utils import (
    clean_text,
    dedupe_locations,
    format_display_location,
    is_valid_http_url,
    normalize_currency,
    normalize_employment_type,
    normalize_pay_period,
    normalize_workplace_type,
    parse_float,
    parse_utc_datetime,
)
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher

_DEFAULT_PAGE_SIZE = 100
_DEFAULT_MAX_PAGES = 50


def _resolve_site_and_base(company: CompanyConfig) -> tuple[str | None, str]:
    """Resolve Lever site slug and API base URL (global or EU)."""
    region = str(company.config.get("region", "")).strip().lower()
    parsed = urlparse(company.careers_url)
    host = parsed.netloc.lower()
    is_eu = region == "eu" or ".eu.lever.co" in host
    api_base = (
        "https://api.eu.lever.co/v0/postings"
        if is_eu
        else "https://api.lever.co/v0/postings"
    )

    for key in ("site", "company_slug", "board_token"):
        configured = company.config.get(key)
        if isinstance(configured, str) and configured.strip():
            return configured.strip(), api_base

    segments = [seg for seg in parsed.path.split("/") if seg]
    if host.endswith("lever.co") and segments:
        if len(segments) >= 3 and segments[0] == "v0" and segments[1] == "postings":
            return segments[2].strip() or None, api_base
        return segments[0].strip() or None, api_base

    return None, api_base


def _build_description(item: dict[str, Any]) -> str:
    """Assemble clean plain-text description from Lever posting fields."""
    sections: list[str] = []

    desc_html = item.get("description")
    desc_plain = item.get("descriptionPlain")
    if isinstance(desc_html, str) and desc_html.strip():
        text = html_to_text(desc_html)
        if text:
            sections.append(text)
    elif isinstance(desc_plain, str) and desc_plain.strip():
        sections.append(desc_plain.strip())

    lists = item.get("lists")
    if isinstance(lists, list):
        for section in lists:
            if not isinstance(section, dict):
                continue
            heading = clean_text(section.get("text"))
            body_raw = section.get("content")
            body = html_to_text(str(body_raw)) if body_raw else ""
            if heading and body:
                sections.append(f"{heading}\n{body}")
            elif heading:
                sections.append(heading)
            elif body:
                sections.append(body)

    add_html = item.get("additional")
    add_plain = item.get("additionalPlain")
    if isinstance(add_html, str) and add_html.strip():
        text = html_to_text(add_html)
        if text:
            sections.append(text)
    elif isinstance(add_plain, str) and add_plain.strip():
        sections.append(add_plain.strip())

    return "\n\n".join(sections)


def _extract_compensation(
    item: dict[str, Any],
) -> tuple[float | None, float | None, str | None, str | None, str | None]:
    """Parse Lever salaryRange and salaryDescriptionPlain into normalized pay fields."""
    pay_min: float | None = None
    pay_max: float | None = None
    pay_currency: str | None = None
    pay_period: str | None = None

    salary_range = item.get("salaryRange")
    if isinstance(salary_range, dict):
        pay_min = parse_float(salary_range.get("min"))
        pay_max = parse_float(salary_range.get("max"))
        pay_currency = normalize_currency(salary_range.get("currency"))
        pay_period = normalize_pay_period(salary_range.get("interval"))

    pay_raw = clean_text(item.get("salaryDescriptionPlain"))
    if pay_raw is None:
        raw_html = item.get("salaryDescription")
        if isinstance(raw_html, str) and raw_html.strip():
            cleaned = html_to_text(raw_html)
            pay_raw = cleaned or None

    return pay_min, pay_max, pay_currency, pay_period, pay_raw


def _parse_job(item: dict[str, Any]) -> RawJob | None:
    """Convert a single Lever API posting into a RawJob."""
    title = clean_text(item.get("text"))
    if not title:
        return None

    raw_id = item.get("id")
    external_job_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    canonical_url = clean_text(item.get("hostedUrl")) or clean_text(item.get("applyUrl"))
    if not canonical_url or not is_valid_http_url(canonical_url):
        return None

    categories = item.get("categories")
    cat = categories if isinstance(categories, dict) else {}

    loc_candidates: list[str | None] = []
    primary_loc = cat.get("location")
    if isinstance(primary_loc, str):
        loc_candidates.append(primary_loc)
    all_locations = cat.get("allLocations")
    if isinstance(all_locations, list):
        for loc in all_locations:
            if isinstance(loc, str):
                loc_candidates.append(loc)

    locations = dedupe_locations(loc_candidates)
    location = format_display_location(locations)

    department = clean_text(cat.get("department"))
    team = clean_text(cat.get("team"))
    employment_type = normalize_employment_type(cat.get("commitment"))

    raw_workplace = clean_text(item.get("workplaceType"))
    work_type_hint = (
        None
        if raw_workplace is None or raw_workplace.casefold() == "unspecified"
        else raw_workplace
    )
    workplace_type = normalize_workplace_type(work_type_hint)

    pay_min, pay_max, pay_currency, pay_period, pay_raw = _extract_compensation(item)

    posted_date = parse_utc_datetime(item.get("createdAt"))

    return RawJob(
        external_job_id=external_job_id,
        canonical_url=canonical_url,
        title=title,
        raw_description=_build_description(item),
        location=location,
        locations=locations,
        department=department,
        team=team,
        employment_type=employment_type,
        workplace_type=workplace_type,
        work_type_hint=work_type_hint,
        pay_min=pay_min,
        pay_max=pay_max,
        pay_currency=pay_currency,
        pay_period=pay_period,
        pay_raw=pay_raw,
        posted_date=posted_date,
    )


def _parse_jobs_batch(raw_items: list[Any]) -> list[RawJob]:
    """Parse a batch of Lever postings into RawJob objects."""
    jobs: list[RawJob] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        parsed = _parse_job(item)
        if parsed is not None:
            jobs.append(parsed)
    return jobs


@register_fetcher("lever")
class LeverFetcher(BaseFetcher):
    """Stateless fetcher for Lever public Postings API."""

    def __init__(self, http_client: HttpClient | None = None) -> None:
        self._http_client = http_client

    async def _fetch_pages(
        self,
        client: HttpClient,
        api_base: str,
        site: str,
        page_size: int,
        max_pages: int,
    ) -> tuple[list[RawJob], int]:
        jobs: list[RawJob] = []
        pages_fetched = 0
        skip = 0

        for _ in range(max_pages):
            query = urlencode({"mode": "json", "limit": page_size, "skip": skip})
            url = f"{api_base}/{site}?{query}"
            payload = await client.get_json(url)
            pages_fetched += 1

            if not isinstance(payload, list):
                raise ValueError("Unexpected Lever API response shape: expected JSON list")

            if not payload:
                break

            jobs.extend(await asyncio.to_thread(_parse_jobs_batch, payload))

            if len(payload) < page_size:
                break
            skip += len(payload)

        return jobs, pages_fetched

    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        started = time.perf_counter()
        pages_fetched = 0

        site, api_base = _resolve_site_and_base(company)
        if not site:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(pages_fetched=0, jobs_found=0, duration_ms=elapsed_ms),
                error="Missing Lever site slug in company config or careers_url",
            )

        page_size = max(1, int(company.config.get("page_size", _DEFAULT_PAGE_SIZE)))
        max_pages = max(1, int(company.config.get("max_pages", _DEFAULT_MAX_PAGES)))

        try:
            if self._http_client is not None:
                jobs, pages_fetched = await self._fetch_pages(
                    self._http_client, api_base, site, page_size, max_pages
                )
            else:
                async with HttpClient() as client:
                    jobs, pages_fetched = await self._fetch_pages(
                        client, api_base, site, page_size, max_pages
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
                error=f"Lever fetch failed for {site}: {exc}",
            )
