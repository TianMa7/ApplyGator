"""Greenhouse Job Board API fetcher."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qs, urlparse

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

_API_BASE = "https://boards-api.greenhouse.io/v1/boards"

_EMPLOYMENT_META_KEYS = frozenset(
    {"employment type", "job type", "commitment", "position type", "time type"}
)
_WORK_TYPE_META_KEYS = frozenset(
    {"workplace type", "work type", "location type", "work arrangement", "remote status"}
)


def _resolve_board_token(company: CompanyConfig) -> str | None:
    """Resolve Greenhouse board token from config or careers_url."""
    configured = company.config.get("board_token")
    if isinstance(configured, str) and configured.strip():
        return configured.strip()

    parsed = urlparse(company.careers_url)
    host = parsed.netloc.lower()
    segments = [seg for seg in parsed.path.split("/") if seg]

    # Embedded board URL: https://boards.greenhouse.io/embed/job_board?for=<token>
    query_for = parse_qs(parsed.query).get("for")
    if query_for and query_for[0].strip():
        return query_for[0].strip()

    if host == "boards-api.greenhouse.io":
        # /v1/boards/<token>/jobs
        if len(segments) >= 3 and segments[0] == "v1" and segments[1] == "boards":
            return segments[2].strip() or None
        return None

    if host.endswith("greenhouse.io") and segments:
        first = segments[0].strip()
        if first and first.lower() != "embed":
            return first

    return None


def _extract_metadata_value(value: Any) -> str | None:
    """Extract a clean display string from a Greenhouse metadata value field."""
    if value is None:
        return None
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return clean_text(value.get("name") or value.get("value"))
    if isinstance(value, list):
        parts = [
            extracted
            for item in value
            if (extracted := _extract_metadata_value(item)) is not None
        ]
        return ", ".join(parts) if parts else None
    return clean_text(value)


def _extract_locations(item: dict[str, Any]) -> tuple[list[str], str | None]:
    """Extract normalized locations list and display location from a Greenhouse job."""
    loc_obj = item.get("location")
    raw_loc_name = loc_obj.get("name") if isinstance(loc_obj, dict) else None
    primary_parts: list[str] = []
    if isinstance(raw_loc_name, str) and raw_loc_name.strip():
        primary_parts = dedupe_locations([part for part in raw_loc_name.split(";")])

    office_candidates: list[str | None] = []
    offices = item.get("offices")
    if isinstance(offices, list):
        for office in offices:
            if isinstance(office, dict):
                office_candidates.append(office.get("location") or office.get("name"))
    office_locs = dedupe_locations(office_candidates)

    if len(primary_parts) > 1:
        locations = primary_parts
        display = format_display_location(locations)
    elif len(office_locs) > 1:
        locations = office_locs
        display = clean_text(raw_loc_name) or format_display_location(locations)
    else:
        locations = primary_parts or office_locs
        display = format_display_location(locations)

    return locations, display


def _parse_job(item: dict[str, Any], board_token: str) -> RawJob | None:
    """Convert a single Greenhouse API job payload into a RawJob."""
    title = clean_text(item.get("title"))
    if not title:
        return None

    raw_id = item.get("id")
    external_job_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None

    canonical_url = clean_text(item.get("absolute_url"))
    if not is_valid_http_url(canonical_url) and external_job_id is not None:
        canonical_url = f"https://boards.greenhouse.io/{board_token}/jobs/{external_job_id}"
    if not canonical_url or not is_valid_http_url(canonical_url):
        return None

    raw_content = item.get("content")
    raw_description = html_to_text(str(raw_content)) if raw_content else ""

    locations, location = _extract_locations(item)

    department: str | None = None
    departments = item.get("departments")
    if isinstance(departments, list):
        dept_names = dedupe_locations(
            [d.get("name") for d in departments if isinstance(d, dict)]
        )
        if dept_names:
            department = ", ".join(dept_names)

    employment_type: str | None = None
    work_type_hint: str | None = None
    metadata = item.get("metadata")
    if isinstance(metadata, list):
        for entry in metadata:
            if not isinstance(entry, dict):
                continue
            meta_name = clean_text(entry.get("name"))
            if not meta_name:
                continue
            key = meta_name.casefold()
            val = _extract_metadata_value(entry.get("value"))
            if not val:
                continue
            if employment_type is None and key in _EMPLOYMENT_META_KEYS:
                employment_type = val
            elif work_type_hint is None and key in _WORK_TYPE_META_KEYS:
                work_type_hint = val

    posted_date = parse_utc_datetime(item.get("first_published")) or parse_utc_datetime(
        item.get("updated_at")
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


@register_fetcher("greenhouse")
class GreenhouseFetcher(BaseFetcher):
    """Stateless fetcher for Greenhouse public Job Board API."""

    def __init__(self, http_client: HttpClient | None = None) -> None:
        self._http_client = http_client

    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        started = time.perf_counter()
        pages_fetched = 0

        board_token = _resolve_board_token(company)
        if not board_token:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(pages_fetched=0, jobs_found=0, duration_ms=elapsed_ms),
                error="Missing Greenhouse board_token in company config or careers_url",
            )

        url = f"{_API_BASE}/{board_token}/jobs?content=true"
        try:
            if self._http_client is not None:
                payload = await self._http_client.get_json(url)
            else:
                async with HttpClient() as client:
                    payload = await client.get_json(url)
            pages_fetched = 1

            if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                raise ValueError("Unexpected Greenhouse API response shape: missing 'jobs' list")

            jobs: list[RawJob] = []
            for item in payload["jobs"]:
                if not isinstance(item, dict):
                    continue
                parsed = _parse_job(item, board_token)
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
                error=f"Greenhouse fetch failed for {board_token}: {exc}",
            )
