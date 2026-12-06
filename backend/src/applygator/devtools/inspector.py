"""ATS detection heuristics, token extraction, API probing, and snapshot saving."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

from pydantic import BaseModel, Field

from applygator.core.http import HttpClient

_GREENHOUSE_RESERVED = frozenset({"embed", "v1", "boards", "jobs", "assets", "static"})
_LEVER_RESERVED = frozenset({"v0", "postings", "assets", "static"})
_ASHBY_RESERVED = frozenset({"embed", "api", "posting-api", "assets", "static"})
_SMARTRECRUITERS_RESERVED = frozenset({"v1", "companies", "postings", "assets", "static"})
_WORKDAY_RESERVED = frozenset({"wday", "cxs", "job", "details", "login", "assets", "static"})
_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2})?$")

_GREENHOUSE_API_RE = re.compile(
    r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
_GREENHOUSE_EMBED_RE = re.compile(
    r"boards\.greenhouse\.io/embed/job_board(?:/js)?\?[^\"'\s<>]*\bfor=([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
_GREENHOUSE_BOARD_RE = re.compile(
    r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)

_LEVER_API_RE = re.compile(
    r"api(\.eu)?\.lever\.co/v0/postings/([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_LEVER_BOARD_RE = re.compile(
    r"jobs(\.eu)?\.lever\.co/([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)

_ASHBY_API_RE = re.compile(
    r"api\.ashbyhq\.com/posting-api/job-board/([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_ASHBY_BOARD_RE = re.compile(
    r"jobs\.ashbyhq\.com/([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)

_WORKDAY_CXS_RE = re.compile(
    r"((?:[A-Za-z0-9-]+)\.wd\d+\.myworkdayjobs\.com)/wday/cxs/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
_WORKDAY_URL_RE = re.compile(
    r"https?://(([A-Za-z0-9-]+)\.wd\d+\.myworkdayjobs\.com)(/[^\"'\s<>]*)?",
    re.IGNORECASE,
)

_SMARTRECRUITERS_API_RE = re.compile(
    r"api\.smartrecruiters\.com/v1/companies/([A-Za-z0-9._-]+)/postings",
    re.IGNORECASE,
)
_SMARTRECRUITERS_BOARD_RE = re.compile(
    r"(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)

_ULTIPRO_BOARD_RE = re.compile(
    r"https?://([A-Za-z0-9-]+\.ultipro\.(?:com|ca))/([A-Za-z0-9_-]+)/JobBoard/([0-9a-fA-F-]{8,})",
    re.IGNORECASE,
)
_ULTIPRO_HOST_RE = re.compile(
    r"https?://([A-Za-z0-9-]+\.ultipro\.(?:com|ca))(?:/([A-Za-z0-9_-]+))?",
    re.IGNORECASE,
)


class AtsDetectionResult(BaseModel):
    """Structured result of ATS detection and board token/slug extraction."""

    ats_type: str | None = None
    token: str | None = None
    api_url: str | None = None
    api_method: Literal["GET", "POST"] = "GET"
    api_payload: dict[str, Any] | None = None
    config_hints: dict[str, Any] = Field(default_factory=dict)


class InspectResult(BaseModel):
    """Result of inspecting a company careers URL and saving a fixture snapshot."""

    company_id: str
    careers_url: str
    detection: AtsDetectionResult
    snapshot_path: Path
    snapshot_format: Literal["json", "html"]
    probed_api: bool = False
    probe_error: str | None = None
    probe_job_count: int | None = None


def _sanitize_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    return cleaned or "company"


def _extract_greenhouse(url: str, html: str) -> AtsDetectionResult | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    token: str | None = None

    if "greenhouse.io" in host:
        qs = parse_qs(parsed.query)
        if "for" in qs and qs["for"]:
            candidate = qs["for"][0].strip()
            if candidate and candidate.lower() not in _GREENHOUSE_RESERVED:
                token = candidate
        if token is None:
            match = _GREENHOUSE_API_RE.search(url)
            if match:
                token = match.group(1)
        if token is None:
            segments = [s for s in parsed.path.split("/") if s]
            if segments and segments[0].lower() not in _GREENHOUSE_RESERVED:
                token = segments[0]

    if token is None and html:
        for pattern in (_GREENHOUSE_API_RE, _GREENHOUSE_EMBED_RE, _GREENHOUSE_BOARD_RE):
            for match in pattern.finditer(html):
                candidate = match.group(1)
                if candidate.lower() not in _GREENHOUSE_RESERVED:
                    token = candidate
                    break
            if token is not None:
                break

    detected = (
        token is not None
        or "greenhouse.io" in host
        or "greenhouse.io" in html.lower()
    )
    if not detected:
        return None

    api_url = (
        f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
        if token
        else None
    )
    hints: dict[str, Any] = {"board_token": token} if token else {}
    return AtsDetectionResult(
        ats_type="greenhouse",
        token=token,
        api_url=api_url,
        config_hints=hints,
    )


def _extract_lever(url: str, html: str) -> AtsDetectionResult | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    slug: str | None = None
    is_eu = ".eu.lever.co" in host

    if "lever.co" in host:
        api_match = _LEVER_API_RE.search(url)
        if api_match:
            is_eu = bool(api_match.group(1))
            slug = api_match.group(2)
        else:
            segments = [s for s in parsed.path.split("/") if s]
            if segments and segments[0].lower() not in _LEVER_RESERVED:
                slug = segments[0]

    if slug is None and html:
        for pattern in (_LEVER_API_RE, _LEVER_BOARD_RE):
            for match in pattern.finditer(html):
                candidate = match.group(2)
                if candidate.lower() not in _LEVER_RESERVED:
                    is_eu = bool(match.group(1))
                    slug = candidate
                    break
            if slug is not None:
                break

    detected = (
        slug is not None
        or "lever.co" in host
        or "api.lever.co" in html.lower()
        or "jobs.lever.co" in html.lower()
        or "api.eu.lever.co" in html.lower()
        or "jobs.eu.lever.co" in html.lower()
    )
    if not detected:
        return None

    api_host = "api.eu.lever.co" if is_eu else "api.lever.co"
    api_url = f"https://{api_host}/v0/postings/{slug}?mode=json" if slug else None
    hints: dict[str, Any] = {}
    if slug:
        hints["site"] = slug
        if is_eu:
            hints["region"] = "eu"
    return AtsDetectionResult(
        ats_type="lever",
        token=slug,
        api_url=api_url,
        config_hints=hints,
    )


def _extract_ashby(url: str, html: str) -> AtsDetectionResult | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    slug: str | None = None

    if "ashbyhq.com" in host:
        api_match = _ASHBY_API_RE.search(url)
        if api_match:
            slug = api_match.group(1)
        else:
            segments = [s for s in parsed.path.split("/") if s]
            if segments and segments[0].lower() not in _ASHBY_RESERVED:
                slug = segments[0]

    if slug is None and html:
        for pattern in (_ASHBY_API_RE, _ASHBY_BOARD_RE):
            for match in pattern.finditer(html):
                candidate = match.group(1)
                if candidate.lower() not in _ASHBY_RESERVED:
                    slug = candidate
                    break
            if slug is not None:
                break

    detected = (
        slug is not None
        or "ashbyhq.com" in host
        or "ashbyhq.com" in html.lower()
    )
    if not detected:
        return None

    api_url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}" if slug else None
    hints: dict[str, Any] = {"job_board_name": slug} if slug else {}
    return AtsDetectionResult(
        ats_type="ashby",
        token=slug,
        api_url=api_url,
        config_hints=hints,
    )


def _parse_workday_site(path: str) -> str | None:
    segments = [s for s in path.split("/") if s]
    if not segments:
        return None
    if len(segments) >= 2 and _LOCALE_RE.match(segments[0]):
        segments = segments[1:]
    for seg in segments:
        if seg.lower() not in _WORKDAY_RESERVED and not _LOCALE_RE.match(seg):
            return seg
    return None


def _extract_workday(url: str, html: str) -> AtsDetectionResult | None:
    wd_host: str | None = None
    tenant: str | None = None
    site: str | None = None

    for source in (url, html):
        if not source:
            continue
        cxs_match = _WORKDAY_CXS_RE.search(source)
        if cxs_match:
            wd_host = cxs_match.group(1).lower()
            tenant = cxs_match.group(2)
            site = cxs_match.group(3)
            break
        url_match = _WORKDAY_URL_RE.search(source)
        if url_match:
            wd_host = url_match.group(1).lower()
            tenant = url_match.group(2)
            site = _parse_workday_site(url_match.group(3) or "")
            break

    lower_url = url.lower()
    lower_html = html.lower()
    detected = (
        wd_host is not None
        or "myworkdayjobs.com" in lower_url
        or "myworkdayjobs.com" in lower_html
        or "myworkdaysite.com" in lower_url
        or "myworkdaysite.com" in lower_html
        or "wday/cxs" in lower_html
    )
    if not detected:
        return None

    token: str | None = None
    if tenant and site:
        token = f"{tenant}/{site}"
    elif tenant:
        token = tenant

    api_url: str | None = None
    api_payload: dict[str, Any] | None = None
    if wd_host and tenant and site:
        api_url = f"https://{wd_host}/wday/cxs/{tenant}/{site}/jobs"
        api_payload = {
            "appliedFacets": {},
            "limit": 20,
            "offset": 0,
            "searchText": "",
        }

    hints: dict[str, Any] = {}
    if wd_host:
        hints["host"] = wd_host
    if tenant:
        hints["tenant"] = tenant
    if site:
        hints["site"] = site

    return AtsDetectionResult(
        ats_type="workday",
        token=token,
        api_url=api_url,
        api_method="POST" if api_url else "GET",
        api_payload=api_payload,
        config_hints=hints,
    )


def _extract_smartrecruiters(url: str, html: str) -> AtsDetectionResult | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    slug: str | None = None

    if "smartrecruiters.com" in host:
        api_match = _SMARTRECRUITERS_API_RE.search(url)
        if api_match:
            slug = api_match.group(1)
        else:
            segments = [s for s in parsed.path.split("/") if s]
            if segments and segments[0].lower() not in _SMARTRECRUITERS_RESERVED:
                slug = segments[0]

    if slug is None and html:
        for pattern in (_SMARTRECRUITERS_API_RE, _SMARTRECRUITERS_BOARD_RE):
            for match in pattern.finditer(html):
                candidate = match.group(1)
                if candidate.lower() not in _SMARTRECRUITERS_RESERVED:
                    slug = candidate
                    break
            if slug is not None:
                break

    detected = (
        slug is not None
        or "smartrecruiters.com" in host
        or "smartrecruiters.com" in html.lower()
    )
    if not detected:
        return None

    api_url = (
        f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100"
        if slug
        else None
    )
    hints: dict[str, Any] = {"company_identifier": slug} if slug else {}
    return AtsDetectionResult(
        ats_type="smartrecruiters",
        token=slug,
        api_url=api_url,
        config_hints=hints,
    )


def _extract_ultipro(url: str, html: str) -> AtsDetectionResult | None:
    up_host: str | None = None
    tenant: str | None = None
    board_id: str | None = None

    for source in (url, html):
        if not source:
            continue
        board_match = _ULTIPRO_BOARD_RE.search(source)
        if board_match:
            up_host = board_match.group(1).lower()
            tenant = board_match.group(2)
            board_id = board_match.group(3)
            break

    if up_host is None:
        for source in (url, html):
            if not source:
                continue
            host_match = _ULTIPRO_HOST_RE.search(source)
            if host_match:
                up_host = host_match.group(1).lower()
                tenant = host_match.group(2)
                break

    lower_url = url.lower()
    lower_html = html.lower()
    detected = (
        up_host is not None
        or "ultipro.com" in lower_url
        or "ultipro.ca" in lower_url
        or "ultipro.com" in lower_html
        or "ultipro.ca" in lower_html
    )
    if not detected:
        return None

    token: str | None = None
    if tenant and board_id:
        token = f"{tenant}/{board_id}"
    elif tenant:
        token = tenant

    api_url: str | None = None
    api_payload: dict[str, Any] | None = None
    if up_host and tenant and board_id:
        api_url = (
            f"https://{up_host}/{tenant}/JobBoard/{board_id}/JobBoardView/LoadSearchResults"
        )
        api_payload = {
            "opportunitySearch": {
                "Top": 50,
                "Skip": 0,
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

    hints: dict[str, Any] = {}
    if up_host:
        hints["host"] = up_host
    if tenant:
        hints["tenant"] = tenant
    if board_id:
        hints["board_id"] = board_id

    return AtsDetectionResult(
        ats_type="ultipro",
        token=token,
        api_url=api_url,
        api_method="POST" if api_url else "GET",
        api_payload=api_payload,
        config_hints=hints,
    )


def detect_ats_details(url: str, html: str | None = None) -> AtsDetectionResult:
    """Detect known ATS provider, board token/slug, and public JSON endpoint."""
    html_text = html or ""
    for extractor in (
        _extract_greenhouse,
        _extract_lever,
        _extract_ashby,
        _extract_workday,
        _extract_smartrecruiters,
        _extract_ultipro,
    ):
        result = extractor(url, html_text)
        if result is not None:
            return result
    return AtsDetectionResult()


def detect_ats(url: str, html: str | None = None) -> str | None:
    """Detect known ATS provider name from careers URL or HTML content."""
    return detect_ats_details(url, html).ats_type


def derive_company_id(url: str) -> str:
    """Derive a filesystem-safe slug from a careers URL or hosted ATS board URL."""
    details = detect_ats_details(url)
    if details.ats_type and details.token:
        if details.ats_type in {"workday", "ultipro"}:
            tenant = details.config_hints.get("tenant") or details.token.split("/")[0]
            return _sanitize_slug(str(tenant))
        return _sanitize_slug(details.token)

    host = urlparse(url).netloc.lower()
    for prefix in ("www.", "careers.", "jobs."):
        if host.startswith(prefix):
            host = host[len(prefix) :]
            break
    parts = [p for p in host.split(".") if p]
    return _sanitize_slug(parts[0] if parts else "company")


def save_snapshot(
    company_id: str,
    content: str | dict[str, Any] | list[Any],
    ext: str = "html",
    fixtures_root: Path = Path("backend/tests/fixtures"),
) -> Path:
    """Save an HTML or JSON snapshot under backend/tests/fixtures/<company_id>/."""
    safe_id = _sanitize_slug(company_id)
    resolved_root = fixtures_root.resolve()
    target_dir = fixtures_root / safe_id
    if not target_dir.resolve().is_relative_to(resolved_root):
        raise ValueError(f"Snapshot directory escapes fixtures root: {company_id!r}")
    target_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(content, (dict, list)):
        serialized = json.dumps(content, indent=2, ensure_ascii=False) + "\n"
        resolved_ext = "json"
    else:
        serialized = content
        resolved_ext = ext.lstrip(".") or "html"
    target_file = target_dir / f"snapshot.{resolved_ext}"
    if not target_file.resolve().is_relative_to(resolved_root):
        raise ValueError(f"Snapshot file escapes fixtures root: {target_file!r}")
    target_file.write_text(serialized, encoding="utf-8")
    return target_file


def _extract_probe_job_count(ats_type: str | None, payload: Any) -> int | None:
    if ats_type == "lever" and isinstance(payload, list):
        return len(payload)
    if not isinstance(payload, dict):
        return None
    if ats_type in {"greenhouse", "ashby"} and isinstance(payload.get("jobs"), list):
        return len(payload["jobs"])
    if ats_type == "workday":
        if isinstance(payload.get("total"), int):
            return int(payload["total"])
        if isinstance(payload.get("jobPostings"), list):
            return len(payload["jobPostings"])
    if ats_type == "smartrecruiters":
        if isinstance(payload.get("totalFound"), int):
            return int(payload["totalFound"])
        if isinstance(payload.get("content"), list):
            return len(payload["content"])
    if isinstance(payload.get("jobs"), list):
        return len(payload["jobs"])
    return None


async def _probe_api(
    client: HttpClient,
    detection: AtsDetectionResult,
) -> tuple[Any | None, str | None]:
    if not detection.api_url:
        return None, None
    try:
        if detection.api_method == "POST":
            data = await client.post_json(detection.api_url, json_body=detection.api_payload)
        else:
            data = await client.get_json(detection.api_url)
    except Exception as exc:
        return None, str(exc)
    if not isinstance(data, (dict, list)):
        return None, f"Unexpected JSON payload type: {type(data).__name__}"
    return data, None


def _try_parse_json_text(text: str) -> dict[str, Any] | list[Any] | None:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    if isinstance(parsed, (dict, list)):
        return parsed
    return None


async def inspect_careers_url(
    careers_url: str,
    *,
    company_id: str | None = None,
    fixtures_root: Path = Path("backend/tests/fixtures"),
    http_client: HttpClient | None = None,
) -> InspectResult:
    """Inspect a careers URL, probe ATS JSON endpoints when possible, and save a snapshot."""
    slug = company_id or derive_company_id(careers_url)

    async def _run(client: HttpClient) -> InspectResult:
        detection = detect_ats_details(careers_url)
        probed_api = False
        probe_error: str | None = None
        html_text: str | None = None

        if detection.api_url:
            probed_api = True
            payload, probe_error = await _probe_api(client, detection)
            if payload is not None:
                saved = save_snapshot(slug, payload, ext="json", fixtures_root=fixtures_root)
                return InspectResult(
                    company_id=slug,
                    careers_url=careers_url,
                    detection=detection,
                    snapshot_path=saved,
                    snapshot_format="json",
                    probed_api=True,
                    probe_job_count=_extract_probe_job_count(detection.ats_type, payload),
                )

        html_text = await client.get_text(careers_url)
        parsed_json = _try_parse_json_text(html_text)
        if parsed_json is not None:
            saved = save_snapshot(slug, parsed_json, ext="json", fixtures_root=fixtures_root)
            return InspectResult(
                company_id=slug,
                careers_url=careers_url,
                detection=detection,
                snapshot_path=saved,
                snapshot_format="json",
                probed_api=probed_api,
                probe_error=probe_error,
                probe_job_count=_extract_probe_job_count(detection.ats_type, parsed_json),
            )

        html_detection = detect_ats_details(careers_url, html_text)
        if html_detection.ats_type is not None:
            detection = html_detection

        if detection.api_url and not probed_api:
            probed_api = True
            payload, probe_error = await _probe_api(client, detection)
            if payload is not None:
                saved = save_snapshot(slug, payload, ext="json", fixtures_root=fixtures_root)
                return InspectResult(
                    company_id=slug,
                    careers_url=careers_url,
                    detection=detection,
                    snapshot_path=saved,
                    snapshot_format="json",
                    probed_api=True,
                    probe_job_count=_extract_probe_job_count(detection.ats_type, payload),
                )

        saved = save_snapshot(slug, html_text, ext="html", fixtures_root=fixtures_root)
        return InspectResult(
            company_id=slug,
            careers_url=careers_url,
            detection=detection,
            snapshot_path=saved,
            snapshot_format="html",
            probed_api=probed_api,
            probe_error=probe_error,
        )

    if http_client is not None:
        return await _run(http_client)
    async with HttpClient() as managed_client:
        return await _run(managed_client)


def format_inspect_report(result: InspectResult) -> str:
    """Format a human-readable CLI summary for an InspectResult."""
    lines = [
        f"Company ID: {result.company_id}",
        f"Detected ATS: {result.detection.ats_type or 'none (custom fetcher candidate)'}",
    ]
    if result.detection.token:
        lines.append(f"ATS Token: {result.detection.token}")
    if result.detection.api_url:
        if result.probed_api and result.probe_error is None:
            count_text = (
                f" ({result.probe_job_count} jobs)"
                if result.probe_job_count is not None
                else ""
            )
            lines.append(f"Probed API: {result.detection.api_url}{count_text}")
        elif result.probe_error:
            lines.append(
                f"Probe failed ({result.detection.api_url}): {result.probe_error}"
            )
    lines.append(f"Saved snapshot: {result.snapshot_path} ({result.snapshot_format})")
    return "\n".join(lines)


_WORKDAY_PROBE_PAYLOAD: dict[str, Any] = {
    "appliedFacets": {},
    "limit": 1,
    "offset": 0,
    "searchText": "",
}
_WORKDAY_PROBE_HEADERS: dict[str, str] = {
    "Content-Type": "application/json",
    "Accept": "application/json",
}


def parse_workday_url(careers_url: str) -> dict[str, str] | None:
    """Parse ``*.myworkdayjobs.com`` URLs into ``host``, ``tenant``, and ``site``.

    Handles optional locale segments (e.g. ``/en-US/``), trailing slashes, and
    direct ``/wday/cxs/{tenant}/{site}/...`` endpoints.
    """
    parsed = urlparse(careers_url.strip())
    host = (parsed.hostname or "").lower().strip()
    if not host.endswith(".myworkdayjobs.com"):
        return None

    labels = [label for label in host.split(".") if label]
    if len(labels) < 3 or not labels[0]:
        return None

    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return None

    # Direct CXS API URL: /wday/cxs/{tenant}/{site}/...
    if (
        len(segments) >= 4
        and segments[0].lower() == "wday"
        and segments[1].lower() == "cxs"
    ):
        return {"host": host, "tenant": segments[2], "site": segments[3]}

    tenant = labels[0]
    site = _parse_workday_site(parsed.path)
    if not site:
        return None

    return {"host": host, "tenant": tenant, "site": site}


async def probe_workday_board(
    host: str,
    tenant: str,
    site: str,
    *,
    http_client: HttpClient | None = None,
) -> dict[str, Any]:
    """Probe the Workday CXS jobs endpoint with ``limit=1``."""
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"

    async def _run(client: HttpClient) -> dict[str, Any]:
        payload = await client.post_json(
            api_url,
            json_body=dict(_WORKDAY_PROBE_PAYLOAD),
            headers=dict(_WORKDAY_PROBE_HEADERS),
        )
        if not isinstance(payload, dict):
            raise ValueError(f"Unexpected Workday probe response type: {type(payload).__name__}")
        return payload

    if http_client is not None:
        return await _run(http_client)
    async with HttpClient() as managed_client:
        return await _run(managed_client)


def format_workday_inspect_report(
    *,
    careers_url: str,
    company_id: str,
    host: str,
    tenant: str,
    site: str,
    total_jobs: int | None,
    snapshot_path: Path | None = None,
) -> str:
    """Format CLI output for a detected Workday board with a ready-to-paste YAML snippet."""
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    display_name = " ".join(part.capitalize() for part in company_id.split("_") if part) or tenant
    total_str = str(total_jobs) if total_jobs is not None else "unknown"

    lines = [
        f"Company ID: {company_id}",
        "Detected ATS: workday",
        f"Probed API: {api_url}",
        f"Total jobs reported: {total_str}",
    ]
    if snapshot_path is not None:
        lines.append(f"Saved snapshot: {snapshot_path} (json)")
    lines.extend(
        [
            "",
            "Suggested config/companies.yaml snippet:",
            f"  - id: {company_id}",
            f"    name: {display_name}",
            f"    careers_url: {careers_url}",
            "    fetcher_type: workday",
            "    config:",
            f"      host: {host}",
            f"      tenant: {tenant}",
            f"      site: {site}",
            "      fetch_details: true",
            "      max_jobs: 200",
            "    enabled: true",
            "    poll_interval_hours: 6",
        ]
    )
    return "\n".join(lines)


async def _inspect_workday_url(
    careers_url: str,
    workday_parts: dict[str, str],
    *,
    company_id: str | None = None,
    fixtures_root: Path = Path("backend/tests/fixtures"),
    http_client: HttpClient | None = None,
) -> str:
    slug = company_id or derive_company_id(careers_url)
    host = workday_parts["host"]
    tenant = workday_parts["tenant"]
    site = workday_parts["site"]
    payload = await probe_workday_board(host, tenant, site, http_client=http_client)
    snapshot_path = save_snapshot(slug, payload, ext="json", fixtures_root=fixtures_root)
    total_jobs: int | None = None
    if isinstance(payload.get("total"), int):
        total_jobs = int(payload["total"])
    elif isinstance(payload.get("jobPostings"), list):
        total_jobs = len(payload["jobPostings"])
    return format_workday_inspect_report(
        careers_url=careers_url,
        company_id=slug,
        host=host,
        tenant=tenant,
        site=site,
        total_jobs=total_jobs,
        snapshot_path=snapshot_path,
    )
