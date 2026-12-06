"""Workday CXS public job board JSON API fetcher."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urljoin, urlparse

from applygator.core.config import CompanyConfig
from applygator.core.html import html_to_text
from applygator.core.http import HttpClient
from applygator.core.schemas import FetchOutcome, FetchStats, RawJob
from applygator.fetchers.ats._utils import (
    clean_text,
    dedupe_locations,
    format_display_location,
    is_valid_http_url,
    normalize_employment_type,
    normalize_workplace_type,
    parse_utc_datetime,
)
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher

logger = logging.getLogger(__name__)

_MAX_PAGE_LIMIT = 20
_DEFAULT_MAX_JOBS = 200
_DETAIL_CONCURRENCY = 5

_POSTED_DAYS_AGO_RE = re.compile(r"^posted\s+(\d+)\s+days?\s+ago$", re.IGNORECASE)


def _normalize_host(raw: str) -> str:
    """Normalize a configured Workday host value to a bare lowercase hostname."""
    trimmed = raw.strip()
    if "://" in trimmed:
        return urlparse(trimmed).netloc.lower()
    return trimmed.strip("/").lower()


def _normalize_external_path(raw_path: str) -> str:
    """Normalize a Workday externalPath to a consistent leading-slash path."""
    trimmed = raw_path.strip()
    if not trimmed:
        return ""
    if is_valid_http_url(trimmed):
        return trimmed.rstrip("/")
    normalized = "/" + trimmed.lstrip("/")
    if len(normalized) > 1:
        normalized = normalized.rstrip("/")
    return normalized


def _build_canonical_url(host: str, site: str, external_path: str) -> str:
    """Resolve a Workday posting externalPath to https://{host}/{site}{externalPath}."""
    base_url = f"https://{host}/{site.strip('/')}/"
    rel_path = external_path.strip().lstrip("/")
    return urljoin(base_url, rel_path)


def parse_workday_posted_on(raw: Any, *, now: datetime | None = None) -> datetime | None:
    """Parse Workday relative postedOn labels into UTC datetimes.

    Supports "Posted Today", "Posted Yesterday", and "Posted N Days Ago".
    Returns None for "Posted 30+ Days Ago" or any unrecognized label.
    """
    text = clean_text(raw)
    if not text:
        return None

    anchor = now if now is not None else datetime.now(UTC)
    anchor = anchor.replace(tzinfo=UTC) if anchor.tzinfo is None else anchor.astimezone(UTC)

    lowered = text.casefold()
    if lowered == "posted today":
        return anchor
    if lowered == "posted yesterday":
        return anchor - timedelta(days=1)

    match = _POSTED_DAYS_AGO_RE.match(text)
    if match:
        days = int(match.group(1))
        return anchor - timedelta(days=days)

    return None


def _resolve_target(company: CompanyConfig) -> tuple[str | None, str | None, str | None]:
    """Resolve (host, tenant, site) from company.config."""
    cfg_host = company.config.get("host")
    cfg_tenant = company.config.get("tenant")
    cfg_site = company.config.get("site")

    host = _normalize_host(cfg_host) if isinstance(cfg_host, str) and cfg_host.strip() else None
    site = cfg_site.strip().strip("/") if isinstance(cfg_site, str) and cfg_site.strip() else None

    tenant: str | None = None
    if isinstance(cfg_tenant, str) and cfg_tenant.strip():
        tenant = cfg_tenant.strip()
    elif host:
        first_label = host.split(".", 1)[0].strip()
        tenant = first_label or None

    return host, tenant, site


def _extract_locations(
    item: dict[str, Any],
    detail_info: dict[str, Any] | None,
) -> list[str]:
    """Extract deduplicated location strings, preferring detail fields when present."""
    detail_candidates: list[str | None] = []
    if detail_info is not None:
        primary = detail_info.get("location")
        if isinstance(primary, str):
            detail_candidates.append(primary)
        additional = detail_info.get("additionalLocations")
        if isinstance(additional, list):
            for entry in additional:
                if isinstance(entry, str):
                    detail_candidates.append(entry)

    detail_locations = dedupe_locations(detail_candidates)
    if detail_locations:
        return detail_locations

    return dedupe_locations([item.get("locationsText")])


def _extract_external_job_id(
    item: dict[str, Any],
    detail_info: dict[str, Any] | None,
    normalized_path: str,
) -> str:
    """Resolve stable dedup key: jobReqId > bulletFields[0] > normalized externalPath."""
    if detail_info is not None:
        req_id = clean_text(detail_info.get("jobReqId"))
        if req_id:
            return req_id

    bullet_fields = item.get("bulletFields")
    if isinstance(bullet_fields, list) and bullet_fields:
        first_bullet = clean_text(bullet_fields[0])
        if first_bullet:
            return first_bullet

    return normalized_path


def _parse_posting(
    item: dict[str, Any],
    *,
    host: str,
    site: str,
    detail_info: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> RawJob | None:
    """Convert a single Workday list item (plus optional detail info) into a RawJob."""
    title = clean_text(item.get("title")) or (
        clean_text(detail_info.get("title")) if detail_info is not None else None
    )
    if not title:
        return None

    raw_external_path = clean_text(item.get("externalPath"))
    if not raw_external_path:
        return None

    normalized_path = _normalize_external_path(raw_external_path)
    canonical_url = _build_canonical_url(host, site, raw_external_path)
    if not is_valid_http_url(canonical_url):
        return None

    external_job_id = _extract_external_job_id(item, detail_info, normalized_path)
    locations = _extract_locations(item, detail_info)
    location = format_display_location(locations)

    raw_description = ""
    if detail_info is not None:
        desc_html = detail_info.get("jobDescription")
        if isinstance(desc_html, str) and desc_html.strip():
            raw_description = html_to_text(desc_html)

    posted_date = (
        parse_utc_datetime(detail_info.get("startDate")) if detail_info is not None else None
    )
    if posted_date is None:
        posted_date = parse_workday_posted_on(item.get("postedOn"), now=now)

    raw_employment = (
        clean_text(detail_info.get("timeType")) if detail_info is not None else None
    ) or clean_text(item.get("timeType"))
    employment_type = normalize_employment_type(raw_employment)

    work_type_hint = (
        clean_text(detail_info.get("remoteType")) if detail_info is not None else None
    ) or clean_text(item.get("remoteType"))
    if work_type_hint is None and any("remote" in loc.casefold() for loc in locations):
        work_type_hint = "Remote"
    workplace_type = normalize_workplace_type(work_type_hint)

    department = (
        clean_text(detail_info.get("department")) if detail_info is not None else None
    )
    if department is None and detail_info is not None:
        raw_family = detail_info.get("jobFamily")
        if isinstance(raw_family, str):
            department = clean_text(raw_family)

    return RawJob(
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


def _parse_postings_batch(
    postings: list[dict[str, Any]],
    *,
    host: str,
    site: str,
    detail_map: dict[str, dict[str, Any]],
    now: datetime,
) -> list[RawJob]:
    """Parse and deduplicate a batch of Workday postings into RawJob objects."""
    jobs: list[RawJob] = []
    seen_keys: set[str] = set()
    for item in postings:
        raw_path = clean_text(item.get("externalPath"))
        normalized_path = _normalize_external_path(raw_path) if raw_path else ""
        job = _parse_posting(
            item,
            host=host,
            site=site,
            detail_info=detail_map.get(normalized_path),
            now=now,
        )
        if job is None:
            continue
        key = job.external_job_id or job.canonical_url
        if key in seen_keys:
            continue
        seen_keys.add(key)
        jobs.append(job)
    return jobs


@register_fetcher("workday")
class WorkdayFetcher(BaseFetcher):
    """Stateless fetcher for Workday CXS public job board JSON API."""

    def __init__(self, http_client: HttpClient | None = None) -> None:
        self._http_client = http_client

    async def _fetch_list_pages(
        self,
        client: HttpClient,
        list_url: str,
        *,
        search_text: str,
        applied_facets: dict[str, Any],
        max_jobs: int,
    ) -> tuple[list[dict[str, Any]], int]:
        postings: list[dict[str, Any]] = []
        pages_fetched = 0
        offset = 0
        total: int | None = None
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        while len(postings) < max_jobs:
            payload = {
                "appliedFacets": applied_facets,
                "limit": _MAX_PAGE_LIMIT,
                "offset": offset,
                "searchText": search_text,
            }
            response = await client.post_json(list_url, payload, headers=headers)
            pages_fetched += 1

            if not isinstance(response, dict):
                raise ValueError("Unexpected Workday CXS response shape: expected JSON object")

            raw_postings = response.get("jobPostings")
            if not isinstance(raw_postings, list):
                raise ValueError(
                    "Unexpected Workday CXS response shape: missing 'jobPostings' list"
                )

            resp_total = response.get("total")
            if isinstance(resp_total, int) and (total is None or resp_total > 0):
                total = resp_total

            page_items = [item for item in raw_postings if isinstance(item, dict)]
            if not page_items:
                break

            postings.extend(page_items)
            offset += len(page_items)

            if len(postings) >= max_jobs:
                postings = postings[:max_jobs]
                break

            if total is not None:
                if offset >= total:
                    break
            elif len(page_items) < _MAX_PAGE_LIMIT:
                break

        return postings, pages_fetched

    async def _fetch_details(
        self,
        client: HttpClient,
        postings: list[dict[str, Any]],
        *,
        host: str,
        tenant: str,
        site: str,
    ) -> dict[str, dict[str, Any]]:
        semaphore = asyncio.Semaphore(_DETAIL_CONCURRENCY)
        details: dict[str, dict[str, Any]] = {}
        headers = {"Accept": "application/json"}
        failed_count = 0

        async def _fetch_one(normalized_path: str) -> None:
            nonlocal failed_count
            detail_url = f"https://{host}/wday/cxs/{tenant}/{site}{normalized_path}"
            async with semaphore:
                try:
                    response = await client.get_json(detail_url, headers=headers)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failed_count += 1
                    logger.debug(
                        "Workday detail fetch failed for %s/%s (%s): %s",
                        tenant,
                        site,
                        normalized_path,
                        exc,
                    )
                    return
            if not isinstance(response, dict):
                return
            info = response.get("jobPostingInfo")
            if isinstance(info, dict):
                details[normalized_path] = info

        unique_paths: list[str] = []
        seen_paths: set[str] = set()
        for item in postings:
            raw_path = clean_text(item.get("externalPath"))
            if not raw_path:
                continue
            normalized = _normalize_external_path(raw_path)
            if normalized and normalized not in seen_paths:
                seen_paths.add(normalized)
                unique_paths.append(normalized)

        await asyncio.gather(*(_fetch_one(path) for path in unique_paths))
        if failed_count > 0:
            logger.warning(
                "Workday detail fetch failed for %d/%d postings on %s/%s",
                failed_count,
                len(unique_paths),
                tenant,
                site,
            )
        if len(unique_paths) >= 5 and failed_count == len(unique_paths):
            raise RuntimeError(
                f"All {len(unique_paths)} Workday detail fetches failed for {tenant}/{site}"
            )
        return details

    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        started = time.perf_counter()
        host, tenant, site = _resolve_target(company)
        if not host or not tenant or not site:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(pages_fetched=0, jobs_found=0, duration_ms=elapsed_ms),
                error=f"Could not resolve Workday host/tenant/site for company {company.id!r}",
            )

        fetch_details = bool(company.config.get("fetch_details", True))
        raw_search_text = company.config.get("search_text", "")
        search_text = str(raw_search_text) if raw_search_text is not None else ""
        raw_facets = company.config.get("applied_facets")
        applied_facets: dict[str, Any] = dict(raw_facets) if isinstance(raw_facets, dict) else {}
        max_jobs = int(company.config.get("max_jobs", _DEFAULT_MAX_JOBS))

        if max_jobs <= 0:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(pages_fetched=0, jobs_found=0, duration_ms=elapsed_ms),
                error=None,
            )

        list_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        pages_fetched = 0
        try:
            if self._http_client is not None:
                postings, pages_fetched = await self._fetch_list_pages(
                    self._http_client,
                    list_url,
                    search_text=search_text,
                    applied_facets=applied_facets,
                    max_jobs=max_jobs,
                )
                detail_map = (
                    await self._fetch_details(
                        self._http_client,
                        postings,
                        host=host,
                        tenant=tenant,
                        site=site,
                    )
                    if fetch_details and postings
                    else {}
                )
            else:
                async with HttpClient() as client:
                    postings, pages_fetched = await self._fetch_list_pages(
                        client,
                        list_url,
                        search_text=search_text,
                        applied_facets=applied_facets,
                        max_jobs=max_jobs,
                    )
                    detail_map = (
                        await self._fetch_details(
                            client,
                            postings,
                            host=host,
                            tenant=tenant,
                            site=site,
                        )
                        if fetch_details and postings
                        else {}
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
                error=f"Workday fetch failed for {tenant}/{site} on {host}: {exc}",
            )

        now = datetime.now(UTC)
        jobs = await asyncio.to_thread(
            _parse_postings_batch,
            postings,
            host=host,
            site=site,
            detail_map=detail_map,
            now=now,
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
