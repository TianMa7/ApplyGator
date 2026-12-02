"""Ashby Job Board Posting API fetcher."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

from applygator.core.config import CompanyConfig
from applygator.core.html import html_to_text
from applygator.core.http import HttpClient
from applygator.core.schemas import FetchOutcome, FetchStats, RawJob
from applygator.fetchers.ats._utils import (
    clean_text,
    dedupe_locations,
    format_display_location,
    is_valid_http_url,
    parse_utc_datetime,
)
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher

_API_BASE = "https://api.ashbyhq.com/posting-api/job-board"


def _resolve_job_board_name(company: CompanyConfig) -> str | None:
    """Resolve Ashby job board name from config or careers_url."""
    for key in ("job_board_name", "board_name", "board_token"):
        configured = company.config.get(key)
        if isinstance(configured, str) and configured.strip():
            return configured.strip()

    parsed = urlparse(company.careers_url)
    host = parsed.netloc.lower()
    segments = [seg for seg in parsed.path.split("/") if seg]

    if host == "api.ashbyhq.com":
        # /posting-api/job-board/<name>
        if len(segments) >= 3 and segments[0] == "posting-api" and segments[1] == "job-board":
            return segments[2].strip() or None
        return None

    if host.endswith("ashbyhq.com") and segments:
        return segments[0].strip() or None

    return None


def _extract_locations(item: dict[str, Any]) -> tuple[list[str], str | None]:
    """Extract primary and secondary locations from an Ashby job posting."""
    candidates: list[str | None] = []

    primary = item.get("location")
    if isinstance(primary, str):
        candidates.append(primary)
    elif isinstance(primary, dict):
        candidates.append(primary.get("name") or primary.get("location"))

    secondary = item.get("secondaryLocations")
    if isinstance(secondary, list):
        for entry in secondary:
            if isinstance(entry, str):
                candidates.append(entry)
            elif isinstance(entry, dict):
                candidates.append(entry.get("location") or entry.get("name"))

    locations = dedupe_locations(candidates)
    return locations, format_display_location(locations)


def _parse_job(item: dict[str, Any]) -> RawJob | None:
    """Convert a single Ashby job board posting into a RawJob."""
    if item.get("isListed") is False:
        return None

    title = clean_text(item.get("title"))
    if not title:
        return None

    raw_id = item.get("id")
    external_job_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    canonical_url = clean_text(item.get("jobUrl")) or clean_text(item.get("applyUrl"))
    if not canonical_url or not is_valid_http_url(canonical_url):
        return None

    desc_html = item.get("descriptionHtml")
    desc_plain = item.get("descriptionPlain")
    if isinstance(desc_html, str) and desc_html.strip():
        raw_description = html_to_text(desc_html)
    elif isinstance(desc_plain, str) and desc_plain.strip():
        raw_description = desc_plain.strip()
    else:
        raw_description = ""

    locations, location = _extract_locations(item)

    department = clean_text(item.get("department")) or clean_text(item.get("team"))
    employment_type = clean_text(item.get("employmentType"))

    work_type_hint = clean_text(item.get("workplaceType"))
    if work_type_hint is None and item.get("isRemote") is True:
        work_type_hint = "Remote"

    posted_date = parse_utc_datetime(item.get("publishedAt")) or parse_utc_datetime(
        item.get("publishedDate")
    )

    return RawJob(
        external_job_id=external_job_id,
        canonical_url=canonical_url,
        title=title,
        raw_description=raw_description,
        location=location,
        locations=locations,
        department=department,
        employment_type=employment_type,
        work_type_hint=work_type_hint,
        posted_date=posted_date,
    )


@register_fetcher("ashby")
class AshbyFetcher(BaseFetcher):
    """Stateless fetcher for Ashby public Job Board Posting API."""

    def __init__(self, http_client: HttpClient | None = None) -> None:
        self._http_client = http_client

    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        started = time.perf_counter()
        pages_fetched = 0

        board_name = _resolve_job_board_name(company)
        if not board_name:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(pages_fetched=0, jobs_found=0, duration_ms=elapsed_ms),
                error="Missing Ashby job_board_name in company config or careers_url",
            )

        url = f"{_API_BASE}/{board_name}?includeCompensation=true"
        try:
            if self._http_client is not None:
                payload = await self._http_client.get_json(url)
            else:
                async with HttpClient() as client:
                    payload = await client.get_json(url)
            pages_fetched = 1

            if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                raise ValueError("Unexpected Ashby API response shape: missing 'jobs' list")

            jobs: list[RawJob] = []
            for item in payload["jobs"]:
                if not isinstance(item, dict):
                    continue
                parsed = _parse_job(item)
                if parsed is not None:
                    jobs.append(parsed)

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
                error=f"Ashby fetch failed for {board_name}: {exc}",
            )
