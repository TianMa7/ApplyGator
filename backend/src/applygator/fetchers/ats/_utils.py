"""Shared pure helper utilities for core ATS fetchers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from applygator.core.html import decode_html_entities


def clean_text(value: Any) -> str | None:
    """Decode HTML entities, strip whitespace, and return None if empty."""
    if value is None:
        return None
    text = decode_html_entities(str(value)).strip()
    return text or None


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
