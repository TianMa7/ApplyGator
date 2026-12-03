"""Shared pure helper utilities for core ATS fetchers."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from applygator.core.html import decode_html_entities

_TOKEN_SEP_RE = re.compile(r"[\s_\-/]+")

_EMPLOYMENT_TYPE_MAP: dict[str, str] = {
    "intern": "intern",
    "internship": "intern",
    "co op": "intern",
    "coop": "intern",
    "student": "intern",
    "fulltime": "full_time",
    "full time": "full_time",
    "ft": "full_time",
    "regular": "full_time",
    "permanent": "full_time",
    "parttime": "part_time",
    "part time": "part_time",
    "pt": "part_time",
    "contract": "contract",
    "contractor": "contract",
    "fixed term": "contract",
    "freelance": "contract",
    "consultant": "contract",
    "temporary": "temporary",
    "temp": "temporary",
    "seasonal": "temporary",
}

_WORKPLACE_TYPE_MAP: dict[str, str] = {
    "remote": "remote",
    "fully remote": "remote",
    "100% remote": "remote",
    "work from home": "remote",
    "wfh": "remote",
    "telecommute": "remote",
    "hybrid": "hybrid",
    "flexible": "hybrid",
    "partial remote": "hybrid",
    "partially remote": "hybrid",
    "onsite": "onsite",
    "on site": "onsite",
    "in office": "onsite",
    "in person": "onsite",
    "office": "onsite",
}

_PAY_PERIOD_MAP: dict[str, str] = {
    "1 year": "year",
    "year": "year",
    "yearly": "year",
    "annual": "year",
    "annually": "year",
    "annum": "year",
    "per year": "year",
    "per year salary": "year",
    "yr": "year",
    "1 month": "month",
    "month": "month",
    "monthly": "month",
    "per month": "month",
    "per month salary": "month",
    "mo": "month",
    "1 hour": "hour",
    "hour": "hour",
    "hourly": "hour",
    "per hour": "hour",
    "per hour wage": "hour",
    "hr": "hour",
}


def clean_text(value: Any) -> str | None:
    """Decode HTML entities, strip whitespace, and return None if empty."""
    if value is None:
        return None
    text = decode_html_entities(str(value)).strip()
    return text or None


def _normalize_key(text: str) -> str:
    """Collapse separators and lowercase for lookup tables."""
    return _TOKEN_SEP_RE.sub(" ", text.casefold()).strip()


def normalize_employment_type(value: Any) -> str | None:
    """Normalize an ATS employment type into canonical values or cleaned raw fallback."""
    cleaned = clean_text(value)
    if not cleaned:
        return None
    key = _normalize_key(cleaned)
    if key in _EMPLOYMENT_TYPE_MAP:
        return _EMPLOYMENT_TYPE_MAP[key]
    if "intern" in key or "co op" in key or "coop" in key:
        return "intern"
    if "full time" in key or "fulltime" in key:
        return "full_time"
    if "part time" in key or "parttime" in key:
        return "part_time"
    if "contract" in key:
        return "contract"
    if "temp" in key or "seasonal" in key:
        return "temporary"
    return cleaned


def normalize_workplace_type(value: Any) -> str | None:
    """Normalize an ATS workplace type into 'onsite', 'hybrid', 'remote', or None."""
    cleaned = clean_text(value)
    if not cleaned:
        return None
    key = _normalize_key(cleaned)
    if key in {"unspecified", "unknown", "none", "n a"}:
        return None
    if key in _WORKPLACE_TYPE_MAP:
        return _WORKPLACE_TYPE_MAP[key]
    if "hybrid" in key:
        return "hybrid"
    if "remote" in key:
        return "remote"
    if "on site" in key or "onsite" in key or "in office" in key or "in person" in key:
        return "onsite"
    return None


def normalize_pay_period(value: Any) -> str | None:
    """Normalize a pay interval string into 'hour', 'month', 'year', or None."""
    cleaned = clean_text(value)
    if not cleaned:
        return None
    key = _normalize_key(cleaned)
    if key in _PAY_PERIOD_MAP:
        return _PAY_PERIOD_MAP[key]
    if "hour" in key:
        return "hour"
    if "month" in key:
        return "month"
    if "year" in key or "annual" in key or "salary" in key:
        return "year"
    return None


def normalize_currency(value: Any) -> str | None:
    """Normalize a currency code (e.g. 'usd' -> 'USD')."""
    cleaned = clean_text(value)
    if not cleaned:
        return None
    upper = cleaned.upper()
    if len(upper) == 3 and upper.isalpha():
        return upper
    return upper


def parse_float(value: Any) -> float | None:
    """Safely parse a finite numeric value into float, returning None otherwise."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def dedupe_locations(candidates: list[str | None]) -> list[str]:
    """Return non-empty, whitespace-cleaned, case-insensitively deduplicated locations."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in candidates:
        cleaned = clean_text(raw)
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def format_display_location(locations: list[str]) -> str | None:
    """Format a list of locations into a clean display string."""
    if not locations:
        return None
    return "; ".join(locations)


def is_valid_http_url(url: str | None) -> bool:
    """Return True if url is an absolute http(s) URL with a network location."""
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def parse_utc_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 string or epoch timestamp (seconds or ms) into UTC datetime."""
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return None
        # Heuristic: timestamps >= 1e11 are epoch milliseconds (e.g. Lever createdAt)
        if ts >= 1e11:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        # Numeric string timestamp
        try:
            numeric = float(raw)
        except ValueError:
            numeric = None
        if numeric is not None:
            return parse_utc_datetime(numeric)

        normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            dt = datetime.fromisoformat(normalized)
        except ValueError:
            return None
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)

    return None
