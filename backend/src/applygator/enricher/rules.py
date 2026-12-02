"""Deterministic regex/keyword rules for job field normalization."""

from __future__ import annotations

import re

from applygator.core.html import html_to_text
from applygator.core.schemas import EnrichedFields, PositionType, WorkType

_INTERN_RE = re.compile(r"\b(intern|internship|co-?op)\b", re.IGNORECASE)
_NEW_GRAD_RE = re.compile(r"\b(new\s+grad|university\s+grad|entry[- ]level)\b", re.IGNORECASE)
_CONTRACT_RE = re.compile(r"\b(contract|contractor|freelance|temporary)\b", re.IGNORECASE)
_PART_TIME_RE = re.compile(r"\b(part[- ]time)\b", re.IGNORECASE)
_FULL_TIME_RE = re.compile(r"\b(full[- ]time)\b", re.IGNORECASE)

_REMOTE_RE = re.compile(r"\b(remote|work\s+from\s+home|wfh)\b", re.IGNORECASE)
_HYBRID_RE = re.compile(r"\b(hybrid)\b", re.IGNORECASE)
_ONSITE_RE = re.compile(r"\b(on[- ]?site|in[- ]?office|in[- ]?person)\b", re.IGNORECASE)

_DURATION_RE = re.compile(
    r"\b(\d+[\s-]*(?:-\s*\d+[\s-]*)?(?:week|weeks|month|months|year|years))\b",
    re.IGNORECASE,
)

_ROLE_KEYWORDS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(machine\s+learning|ml|ai)\b", re.IGNORECASE), "ML / AI"),
    (re.compile(r"\b(data\s+scientist|data\s+science)\b", re.IGNORECASE), "Data Science"),
    (re.compile(r"\b(data\s+engineer)\b", re.IGNORECASE), "Data Engineering"),
    (re.compile(r"\b(frontend|front-end|ui\s+engineer)\b", re.IGNORECASE), "Frontend"),
    (re.compile(r"\b(backend|back-end|systems\s+engineer)\b", re.IGNORECASE), "Backend"),
    (re.compile(r"\b(full[- ]?stack)\b", re.IGNORECASE), "Full Stack"),
    (
        re.compile(r"\b(devops|sre|site\s+reliability|infrastructure)\b", re.IGNORECASE),
        "Infra / SRE",
    ),
    (re.compile(r"\b(security|appsec|infosec)\b", re.IGNORECASE), "Security"),
    (re.compile(r"\b(product\s+manager|product\s+management)\b", re.IGNORECASE), "Product"),
    (re.compile(r"\b(software\s+engineer|swe|developer)\b", re.IGNORECASE), "Software Engineering"),
]


def extract_deterministic(
    title: str, raw_description: str, location: str | None = None
) -> EnrichedFields:
    """Extract normalized fields from title, description, and location using regex/keywords."""
    clean_title = html_to_text(title, collapse_whitespace=True)
    clean_location = html_to_text(location, collapse_whitespace=True) if location else None
    if clean_location == "":
        clean_location = None
    clean_description = html_to_text(raw_description)

    combined = f"{clean_title}\n{clean_location or ''}\n{clean_description}"

    position_type = PositionType.UNKNOWN
    if _INTERN_RE.search(combined):
        position_type = PositionType.INTERN
    elif _NEW_GRAD_RE.search(combined):
        position_type = PositionType.NEW_GRAD
    elif _CONTRACT_RE.search(combined):
        position_type = PositionType.CONTRACT
    elif _PART_TIME_RE.search(combined):
        position_type = PositionType.PART_TIME
    elif _FULL_TIME_RE.search(combined):
        position_type = PositionType.FULL_TIME

    work_type = WorkType.UNKNOWN
    if _HYBRID_RE.search(combined):
        work_type = WorkType.HYBRID
    elif _REMOTE_RE.search(combined):
        work_type = WorkType.REMOTE
    elif _ONSITE_RE.search(combined):
        work_type = WorkType.ONSITE

    duration: str | None = None
    dur_match = _DURATION_RE.search(combined)
    if dur_match:
        duration = dur_match.group(1).strip()

    role: str | None = None
    for pattern, label in _ROLE_KEYWORDS:
        if pattern.search(clean_title):
            role = label
            break

    return EnrichedFields(
        role=role,
        position_type=position_type,
        work_type=work_type,
        duration=duration,
        location=clean_location,
    )
