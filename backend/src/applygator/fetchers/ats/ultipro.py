"""UKG Pro / UltiPro Recruiting JobBoard API fetcher."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any
from urllib.parse import quote, urlparse

from selectolax.lexbor import LexborHTMLParser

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

_DEFAULT_PAGE_SIZE = 50
_DEFAULT_MAX_PAGES = 50
_DETAIL_CONCURRENCY = 5

_ULTIPRO_URL_RE = re.compile(
    r"https?://([A-Za-z0-9-]+\.ultipro\.(?:com|ca))/([A-Za-z0-9_-]+)/JobBoard/([0-9a-fA-F-]{8,})",
    re.IGNORECASE,
)

_CANDIDATE_DETAIL_CALL_RE = re.compile(r"CandidateOpportunityDetail\s*\(\s*\{")


def _normalize_host(raw: str) -> str:
    """Normalize a configured UltiPro host value to a bare lowercase hostname."""
    trimmed = raw.strip()
    if "://" in trimmed:
        return urlparse(trimmed).netloc.lower()
    return trimmed.strip("/").lower()


def _resolve_board_target(company: CompanyConfig) -> tuple[str | None, str | None, str | None]:
    """Resolve (host, tenant, board_id) from company.config with fallback to careers_url."""
    cfg_host = company.config.get("host")
    cfg_tenant = company.config.get("tenant")
    cfg_board_id = company.config.get("board_id")

    host = _normalize_host(cfg_host) if isinstance(cfg_host, str) and cfg_host.strip() else None
    tenant = cfg_tenant.strip() if isinstance(cfg_tenant, str) and cfg_tenant.strip() else None
    board_id = (
        cfg_board_id.strip() if isinstance(cfg_board_id, str) and cfg_board_id.strip() else None
    )

    if host and tenant and board_id:
        return host, tenant, board_id

    match = _ULTIPRO_URL_RE.search(company.careers_url)
    if match:
        host = host or match.group(1).lower()
        tenant = tenant or match.group(2)
        board_id = board_id or match.group(3)

    return host, tenant, board_id


def _build_search_payload(top: int, skip: int) -> dict[str, Any]:
    """Build the JSON request body for UltiPro LoadSearchResults."""
    return {
        "opportunitySearch": {
            "Top": top,
            "Skip": skip,
            "QueryString": "",
            "OrderBy": [
                {
                    "Value": "postedDateDesc",
                    "PropertyName": "PostedDate",
                    "Ascending": False,
                }
            ],
            "Filters": [],
        },
        "matchCriteria": {
            "PreferredJobs": [],
            "Educations": [],
            "LicenseAndCertifications": [],
            "Skills": [],
            "hasNoLicenses": False,
            "SkippedSkills": [],
        },
    }


def _extract_location_string(entry: Any) -> str | None:
    """Extract a clean location string from an UltiPro Locations entry."""
    if isinstance(entry, str):
        return clean_text(entry)
    if not isinstance(entry, dict):
        return None

    localized = clean_text(entry.get("LocalizedName") or entry.get("localizedName"))
    if localized:
        return localized

    address = entry.get("Address") or entry.get("address")
    if isinstance(address, dict):
        city = clean_text(address.get("City") or address.get("city"))
        state_obj = address.get("State") or address.get("state")
        state = (
            clean_text(state_obj.get("Code") or state_obj.get("Name"))
            if isinstance(state_obj, dict)
            else clean_text(state_obj)
        )
        country_obj = address.get("Country") or address.get("country")
        country = (
            clean_text(country_obj.get("Code") or country_obj.get("Name"))
            if isinstance(country_obj, dict)
            else clean_text(country_obj)
        )
        parts = [p for p in (city, state, country) if p]
        if parts:
            return ", ".join(parts)

    return clean_text(entry.get("LocalizedDescription") or entry.get("localizedDescription"))


def _extract_detail_text(detail_html: str) -> str:
    """Extract clean plain-text description from UltiPro's embedded CandidateOpportunityDetail JSON.

    UltiPro OpportunityDetail pages are Knockout.js SPAs whose static DOM contains
    empty data-bound template shells while the real opportunity payload lives inside a
    ``<script>`` call to ``CandidateOpportunityDetail({...})``. Returns ``""`` when the
    embedded payload or its ``Description`` field is absent so callers fall back cleanly
    to ``BriefDescription`` rather than capturing Knockout template noise.
    """
    if not detail_html or not detail_html.strip():
        return ""

    decoder = json.JSONDecoder()
    tree = LexborHTMLParser(detail_html)
    for script_node in tree.css("script"):
        script_text = script_node.text()
        if not script_text or "CandidateOpportunityDetail" not in script_text:
            continue

        for match in _CANDIDATE_DETAIL_CALL_RE.finditer(script_text):
            brace_idx = match.end() - 1
            try:
                parsed, _ = decoder.raw_decode(script_text, brace_idx)
            except json.JSONDecodeError:
                continue

            if not isinstance(parsed, dict):
                continue

            desc_raw = parsed.get("Description")
            if not isinstance(desc_raw, str) or not desc_raw.strip():
                desc_raw = parsed.get("description")
            if isinstance(desc_raw, str) and desc_raw.strip():
                cleaned = html_to_text(desc_raw)
                if cleaned:
                    return cleaned

    return ""


def _extract_employment_type(item: dict[str, Any]) -> str | None:
    """Extract normalized employment type hint from an UltiPro opportunity."""
    explicit = clean_text(item.get("EmploymentType") or item.get("employmentType"))
    if explicit:
        return explicit

    full_time = item.get("FullTime")
    if full_time is None:
        full_time = item.get("fullTime")
    if isinstance(full_time, bool):
        return "Full-time" if full_time else "Part-time"
    return None


def _extract_work_type_hint(item: dict[str, Any], locations: list[str]) -> str | None:
    """Extract work type hint (e.g. Remote, Hybrid) from UltiPro opportunity fields."""
    is_remote = item.get("IsRemote")
    if is_remote is None:
        is_remote = item.get("isRemote")
    if is_remote is True:
        return "Remote"

    for key in ("WorkType", "workType", "WorkplaceType", "workplaceType", "RemoteType"):
        val = clean_text(item.get(key))
        if val:
            return val

    if any("remote" in loc.casefold() for loc in locations):
        return "Remote"
    return None


def _build_canonical_url(host: str, tenant: str, board_id: str, opportunity_id: str) -> str:
    """Construct the canonical OpportunityDetail URL without tracking query params."""
    encoded_id = quote(opportunity_id, safe="")
    return f"https://{host}/{tenant}/JobBoard/{board_id}/OpportunityDetail?opportunityId={encoded_id}"


def _parse_opportunity(
    item: dict[str, Any],
    host: str,
    tenant: str,
    board_id: str,
    detail_description: str | None = None,
) -> RawJob | None:
    """Convert a single UltiPro opportunity dictionary into a RawJob."""
    title = clean_text(item.get("Title") or item.get("title"))
    if not title:
        return None

    raw_id = item.get("Id") or item.get("id")
    external_job_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    if not external_job_id:
        return None

    canonical_url = _build_canonical_url(host, tenant, board_id, external_job_id)
    if not is_valid_http_url(canonical_url):
        return None

    raw_locations = item.get("Locations") or item.get("locations")
    loc_candidates: list[str | None] = []
    if isinstance(raw_locations, list):
        for loc_entry in raw_locations:
            loc_candidates.append(_extract_location_string(loc_entry))

    locations = dedupe_locations(loc_candidates)
    location = format_display_location(locations)

    department = (
        clean_text(item.get("JobCategoryName") or item.get("jobCategoryName"))
        or clean_text(item.get("Department") or item.get("department"))
        or clean_text(item.get("OrganizationUnit") or item.get("organizationUnit"))
    )
    employment_type = _extract_employment_type(item)
    work_type_hint = _extract_work_type_hint(item, locations)
    posted_date = parse_utc_datetime(item.get("PostedDate") or item.get("postedDate"))

    brief_raw = item.get("BriefDescription") or item.get("briefDescription")
    brief_text = html_to_text(str(brief_raw)) if brief_raw else ""
    raw_description = detail_description if detail_description else brief_text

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


@register_fetcher("ultipro")
class UltiProFetcher(BaseFetcher):
    """Stateless fetcher for UKG Pro / UltiPro Recruiting public JobBoard API."""

    def __init__(self, http_client: HttpClient | None = None) -> None:
        self._http_client = http_client

    async def _fetch_search_pages(
        self,
        client: HttpClient,
        search_url: str,
        page_size: int,
        max_pages: int,
    ) -> tuple[list[dict[str, Any]], int]:
        opportunities: list[dict[str, Any]] = []
        pages_fetched = 0
        skip = 0

        while pages_fetched < max_pages:
            payload = _build_search_payload(top=page_size, skip=skip)
            response = await client.post_json(search_url, payload)
            pages_fetched += 1

            if not isinstance(response, dict):
                raise ValueError("Unexpected UltiPro response shape: expected JSON object")

            raw_items = response.get("opportunities")
            if raw_items is None:
                raw_items = response.get("Opportunities")
            if not isinstance(raw_items, list):
                raise ValueError("Unexpected UltiPro response shape: missing 'opportunities' list")

            page_dicts = [item for item in raw_items if isinstance(item, dict)]
            opportunities.extend(page_dicts)

            total_count = response.get("totalCount")
            if total_count is None:
                total_count = response.get("TotalCount")

            if not page_dicts or len(page_dicts) < page_size:
                break
            if isinstance(total_count, int) and skip + len(page_dicts) >= total_count:
                break

            skip += page_size

        return opportunities, pages_fetched

    async def _fetch_detail_descriptions(
        self,
        client: HttpClient,
        opportunities: list[dict[str, Any]],
        host: str,
        tenant: str,
        board_id: str,
    ) -> dict[str, str]:
        semaphore = asyncio.Semaphore(_DETAIL_CONCURRENCY)
        descriptions: dict[str, str] = {}

        async def _fetch_one(opp_id: str) -> None:
            detail_url = _build_canonical_url(host, tenant, board_id, opp_id)
            async with semaphore:
                try:
                    html = await client.get_text(detail_url)
                except Exception:
                    return
            extracted = _extract_detail_text(html)
            if extracted:
                descriptions[opp_id] = extracted

        opp_ids: list[str] = []
        seen_ids: set[str] = set()
        for item in opportunities:
            raw_id = item.get("Id") or item.get("id")
            if raw_id is None:
                continue
            opp_id = str(raw_id).strip()
            if opp_id and opp_id not in seen_ids:
                seen_ids.add(opp_id)
                opp_ids.append(opp_id)

        await asyncio.gather(*(_fetch_one(opp_id) for opp_id in opp_ids))
        return descriptions

    async def fetch(self, company: CompanyConfig) -> FetchOutcome:
        started = time.perf_counter()
        host, tenant, board_id = _resolve_board_target(company)
        if not host or not tenant or not board_id:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return FetchOutcome(
                jobs=[],
                stats=FetchStats(pages_fetched=0, jobs_found=0, duration_ms=elapsed_ms),
                error=(
                    f"Could not resolve UltiPro host/tenant/board_id for company {company.id!r}"
                ),
            )

        page_size = int(company.config.get("page_size", _DEFAULT_PAGE_SIZE))
        max_pages = int(company.config.get("max_pages", _DEFAULT_MAX_PAGES))
        fetch_details = bool(company.config.get("fetch_details", True))
        search_url = f"https://{host}/{tenant}/JobBoard/{board_id}/JobBoardView/LoadSearchResults"

        pages_fetched = 0
        try:
            if self._http_client is not None:
                opportunities, pages_fetched = await self._fetch_search_pages(
                    self._http_client, search_url, page_size, max_pages
                )
                detail_map = (
                    await self._fetch_detail_descriptions(
                        self._http_client, opportunities, host, tenant, board_id
                    )
                    if fetch_details and opportunities
                    else {}
                )
            else:
                async with HttpClient() as client:
                    opportunities, pages_fetched = await self._fetch_search_pages(
                        client, search_url, page_size, max_pages
                    )
                    detail_map = (
                        await self._fetch_detail_descriptions(
                            client, opportunities, host, tenant, board_id
                        )
                        if fetch_details and opportunities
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
                error=f"UltiPro fetch failed for {tenant}/{board_id} on {host}: {exc}",
            )

        jobs: list[RawJob] = []
        seen_keys: set[str] = set()
        for item in opportunities:
            raw_id = item.get("Id") or item.get("id")
            opp_id = str(raw_id).strip() if raw_id is not None else ""
            job = _parse_opportunity(
                item,
                host=host,
                tenant=tenant,
                board_id=board_id,
                detail_description=detail_map.get(opp_id),
            )
            if job is None:
                continue
            key = job.external_job_id or job.canonical_url
            if key in seen_keys:
                continue
            seen_keys.add(key)
            jobs.append(job)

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
