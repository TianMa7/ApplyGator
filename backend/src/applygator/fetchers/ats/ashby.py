"""Ashby Job Board Posting API fetcher."""

from __future__ import annotations

import asyncio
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
    normalize_currency,
    normalize_employment_type,
    normalize_pay_period,
    normalize_workplace_type,
    parse_float,
    parse_utc_datetime,
)
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher

_API_BASE = "https://api.ashbyhq.com/posting-api/job-board"

_PREFERRED_COMP_TYPES = frozenset({"salary", "hourly", "wage", "base", "basesalary"})
_NON_CASH_COMP_TYPES = frozenset({"equitypercentage", "equitycashvalue", "equity", "bonus"})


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


def _format_postal_address(address: Any) -> tuple[str | None, str | None, str | None]:
    """Extract (formatted_address, locality, country) from Ashby address.postalAddress."""
    if not isinstance(address, dict):
        return None, None, None
    postal = address.get("postalAddress")
    if not isinstance(postal, dict):
        return None, None, None

    locality = clean_text(postal.get("addressLocality"))
    region = clean_text(postal.get("addressRegion"))
    country = clean_text(postal.get("addressCountry"))

    parts = [part for part in (locality, region, country) if part]
    if not parts:
        return None, None, None
    return ", ".join(parts), locality, country


def _is_sparse_location(
    raw_location: str | None,
    locality: str | None,
    country: str | None,
) -> bool:
    """Return True if raw_location is missing or a broad region while locality exists."""
    if not raw_location:
        return True
    if not locality:
        return False
    lowered = raw_location.casefold()
    if "," not in raw_location:
        if country and lowered == country.casefold():
            return True
        if lowered in {"us", "usa", "united states", "canada", "uk", "united kingdom", "remote"}:
            return True
    return False


def _extract_locations(item: dict[str, Any]) -> tuple[list[str], str | None]:
    """Extract primary and secondary locations from an Ashby job posting."""
    candidates: list[str | None] = []

    primary_raw: str | None = None
    primary = item.get("location")
    if isinstance(primary, str):
        primary_raw = clean_text(primary)
    elif isinstance(primary, dict):
        primary_raw = clean_text(primary.get("name") or primary.get("location"))

    postal_str, locality, country = _format_postal_address(item.get("address"))
    if postal_str and _is_sparse_location(primary_raw, locality, country):
        candidates.append(postal_str)
    elif primary_raw:
        candidates.append(primary_raw)
    elif postal_str:
        candidates.append(postal_str)

    secondary = item.get("secondaryLocations")
    if isinstance(secondary, list):
        for entry in secondary:
            if isinstance(entry, str):
                candidates.append(entry)
            elif isinstance(entry, dict):
                sec_loc = clean_text(entry.get("location") or entry.get("name"))
                sec_postal, sec_loc_city, sec_country = _format_postal_address(entry.get("address"))
                if sec_postal and _is_sparse_location(sec_loc, sec_loc_city, sec_country):
                    candidates.append(sec_postal)
                elif sec_loc:
                    candidates.append(sec_loc)
                elif sec_postal:
                    candidates.append(sec_postal)

    locations = dedupe_locations(candidates)
    return locations, format_display_location(locations)


def _select_compensation_component(comp: dict[str, Any]) -> dict[str, Any] | None:
    """Select the primary salary/hourly compensation component from Ashby's payload."""
    components: list[dict[str, Any]] = []

    summary_components = comp.get("summaryComponents")
    if isinstance(summary_components, list):
        components.extend(c for c in summary_components if isinstance(c, dict))

    tiers = comp.get("compensationTiers")
    if isinstance(tiers, list):
        for tier in tiers:
            if not isinstance(tier, dict):
                continue
            tier_components = tier.get("components")
            if isinstance(tier_components, list):
                components.extend(c for c in tier_components if isinstance(c, dict))

    def _has_range(component: dict[str, Any]) -> bool:
        return (
            parse_float(component.get("minValue")) is not None
            or parse_float(component.get("maxValue")) is not None
        )

    ranged = [c for c in components if _has_range(c)]
    if not ranged:
        return None

    for comp_item in ranged:
        comp_type = (clean_text(comp_item.get("compensationType")) or "").casefold()
        if comp_type in _PREFERRED_COMP_TYPES:
            return comp_item

    for comp_item in ranged:
        comp_type = (clean_text(comp_item.get("compensationType")) or "").casefold()
        if comp_type not in _NON_CASH_COMP_TYPES:
            return comp_item

    return ranged[0]


def _extract_compensation(
    item: dict[str, Any],
) -> tuple[float | None, float | None, str | None, str | None, str | None]:
    """Parse Ashby compensation into (pay_min, pay_max, pay_currency, pay_period, pay_raw)."""
    comp = item.get("compensation")
    if not isinstance(comp, dict):
        return None, None, None, None, None

    pay_raw = clean_text(comp.get("compensationTierSummary")) or clean_text(
        comp.get("scrapeableCompensationSalarySummary")
    )

    component = _select_compensation_component(comp)
    if component is None:
        return None, None, None, None, pay_raw

    pay_min = parse_float(component.get("minValue"))
    pay_max = parse_float(component.get("maxValue"))
    pay_currency = normalize_currency(component.get("currencyCode"))
    pay_period = normalize_pay_period(component.get("interval"))
    if pay_raw is None:
        pay_raw = clean_text(component.get("summary"))

    return pay_min, pay_max, pay_currency, pay_period, pay_raw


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

    department = clean_text(item.get("department"))
    team = clean_text(item.get("team"))
    employment_type = normalize_employment_type(item.get("employmentType"))

    # Prefer explicit workplaceType (OnSite / Hybrid / Remote) over isRemote,
    # because Ashby sets isRemote=true for both Remote and Hybrid postings.
    raw_workplace = clean_text(item.get("workplaceType"))
    workplace_type = normalize_workplace_type(raw_workplace)
    work_type_hint = raw_workplace
    if workplace_type is None and item.get("isRemote") is True:
        workplace_type = "remote"
        if work_type_hint is None:
            work_type_hint = "Remote"

    pay_min, pay_max, pay_currency, pay_period, pay_raw = _extract_compensation(item)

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
    """Parse a batch of Ashby job payloads into RawJob objects."""
    jobs: list[RawJob] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        parsed = _parse_job(item)
        if parsed is not None:
            jobs.append(parsed)
    return jobs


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

            jobs = await asyncio.to_thread(_parse_jobs_batch, payload["jobs"])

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
