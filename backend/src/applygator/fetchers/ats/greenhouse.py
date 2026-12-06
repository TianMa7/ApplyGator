"""Greenhouse Job Board API fetcher."""

from __future__ import annotations

import asyncio
import logging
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
    normalize_currency,
    normalize_employment_type,
    normalize_pay_period,
    normalize_workplace_type,
    parse_float,
    parse_utc_datetime,
)
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher

logger = logging.getLogger(__name__)

_API_BASE = "https://boards-api.greenhouse.io/v1/boards"
_PAY_TRANSPARENCY_CONCURRENCY = 5

_EMPLOYMENT_META_KEYS = frozenset(
    {"employment type", "job type", "commitment", "position type", "time type"}
)
_WORK_TYPE_META_KEYS = frozenset(
    {"workplace type", "work type", "location type", "work arrangement", "remote status"}
)
_TEAM_META_KEYS = frozenset({"team", "sub-team", "subteam", "group"})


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


def _parse_pay_ranges(
    payload: dict[str, Any] | None,
) -> tuple[float | None, float | None, str | None, str | None, str | None]:
    """Extract (pay_min, pay_max, pay_currency, pay_period, pay_raw) from pay_input_ranges."""
    if not isinstance(payload, dict):
        return None, None, None, None, None

    ranges = payload.get("pay_input_ranges")
    if not isinstance(ranges, list) or not ranges:
        return None, None, None, None, None

    range_dicts = [entry for entry in ranges if isinstance(entry, dict)]
    if not range_dicts:
        return None, None, None, None, None

    selected = next(
        (
            entry
            for entry in range_dicts
            if parse_float(entry.get("min_cents")) is not None
            or parse_float(entry.get("max_cents")) is not None
        ),
        range_dicts[0],
    )

    min_cents = parse_float(selected.get("min_cents"))
    max_cents = parse_float(selected.get("max_cents"))
    pay_min = round(min_cents / 100.0, 2) if min_cents is not None else None
    pay_max = round(max_cents / 100.0, 2) if max_cents is not None else None
    pay_currency = normalize_currency(selected.get("currency_type"))

    pay_period = normalize_pay_period(selected.get("interval"))
    if pay_period is None:
        for hint_key in ("title", "blurb"):
            inferred = normalize_pay_period(selected.get(hint_key))
            if inferred is not None:
                pay_period = inferred
                break

    pay_raw = clean_text(selected.get("blurb")) or clean_text(selected.get("title"))
    return pay_min, pay_max, pay_currency, pay_period, pay_raw


def _parse_job(
    item: dict[str, Any],
    board_token: str,
    detail_payload: dict[str, Any] | None = None,
) -> RawJob | None:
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

    raw_employment: str | None = None
    work_type_hint: str | None = None
    team: str | None = None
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
            if raw_employment is None and key in _EMPLOYMENT_META_KEYS:
                raw_employment = val
            elif work_type_hint is None and key in _WORK_TYPE_META_KEYS:
                work_type_hint = val
            elif team is None and key in _TEAM_META_KEYS:
                team = val

    employment_type = normalize_employment_type(raw_employment)
    workplace_type = normalize_workplace_type(work_type_hint)

    pay_min, pay_max, pay_currency, pay_period, pay_raw = _parse_pay_ranges(
        detail_payload if detail_payload is not None else item
    )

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


def _parse_jobs_batch(
    raw_items: list[dict[str, Any]],
    board_token: str,
    detail_map: dict[str, dict[str, Any]],
) -> list[RawJob]:
    """Parse a batch of Greenhouse job items into RawJob objects."""
    jobs: list[RawJob] = []
    for item in raw_items:
        raw_id = item.get("id")
        job_id = str(raw_id).strip() if raw_id is not None else ""
        parsed = _parse_job(
            item,
            board_token,
            detail_payload=detail_map.get(job_id),
        )
        if parsed is not None:
            jobs.append(parsed)
    return jobs


@register_fetcher("greenhouse")
class GreenhouseFetcher(BaseFetcher):
    """Stateless fetcher for Greenhouse public Job Board API."""

    def __init__(self, http_client: HttpClient | None = None) -> None:
        self._http_client = http_client

    async def _fetch_pay_transparency_details(
        self,
        client: HttpClient,
        board_token: str,
        raw_items: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Fetch per-job pay transparency details bounded by a semaphore."""
        semaphore = asyncio.Semaphore(_PAY_TRANSPARENCY_CONCURRENCY)
        details: dict[str, dict[str, Any]] = {}
        failed_count = 0

        async def _fetch_one(job_id: str) -> None:
            nonlocal failed_count
            detail_url = f"{_API_BASE}/{board_token}/jobs/{job_id}?pay_transparency=true"
            async with semaphore:
                try:
                    response = await client.get_json(detail_url)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failed_count += 1
                    logger.debug(
                        "Greenhouse pay transparency fetch failed for %s/%s: %s",
                        board_token,
                        job_id,
                        exc,
                    )
                    return
            if isinstance(response, dict):
                details[job_id] = response

        unique_ids: list[str] = []
        seen_ids: set[str] = set()
        for item in raw_items:
            raw_id = item.get("id")
            if raw_id is None:
                continue
            job_id = str(raw_id).strip()
            if job_id and job_id not in seen_ids:
                seen_ids.add(job_id)
                unique_ids.append(job_id)

        await asyncio.gather(*(_fetch_one(job_id) for job_id in unique_ids))
        if failed_count > 0:
            logger.warning(
                "Greenhouse pay transparency fetch failed for %d/%d jobs on board %s",
                failed_count,
                len(unique_ids),
                board_token,
            )
        if len(unique_ids) >= 5 and failed_count == len(unique_ids):
            raise RuntimeError(
                f"All {len(unique_ids)} Greenhouse detail fetches failed for {board_token}"
            )
        return details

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

        fetch_pay_transparency = bool(company.config.get("fetch_pay_transparency", False))
        url = f"{_API_BASE}/{board_token}/jobs?content=true"
        try:
            if self._http_client is not None:
                payload = await self._http_client.get_json(url)
                pages_fetched = 1
                if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                    raise ValueError(
                        "Unexpected Greenhouse API response shape: missing 'jobs' list"
                    )
                raw_items = [item for item in payload["jobs"] if isinstance(item, dict)]
                detail_map = (
                    await self._fetch_pay_transparency_details(
                        self._http_client, board_token, raw_items
                    )
                    if fetch_pay_transparency and raw_items
                    else {}
                )
            else:
                async with HttpClient() as client:
                    payload = await client.get_json(url)
                    pages_fetched = 1
                    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                        raise ValueError(
                            "Unexpected Greenhouse API response shape: missing 'jobs' list"
                        )
                    raw_items = [item for item in payload["jobs"] if isinstance(item, dict)]
                    detail_map = (
                        await self._fetch_pay_transparency_details(
                            client, board_token, raw_items
                        )
                        if fetch_pay_transparency and raw_items
                        else {}
                    )

            jobs = await asyncio.to_thread(_parse_jobs_batch, raw_items, board_token, detail_map)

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
