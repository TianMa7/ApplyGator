"""Deterministic regex/keyword rules for job field normalization."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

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

# Explicit internship term patterns (e.g., "Winter 2027", "Winter/Summer 2027")
_TERM_MULTI_RE = re.compile(
    r"\b((?:winter|summer|fall|autumn)"
    r"(?:\s*(?:/|,|\band\b|\bor\b|&)\s*(?:winter|summer|fall|autumn))*)\s+2027\b",
    re.IGNORECASE,
)
_SEASON_TOKEN_RE = re.compile(r"\b(winter|summer|fall|autumn)\b", re.IGNORECASE)
_CANONICAL_TERMS: tuple[str, ...] = ("Winter 2027", "Summer 2027", "Fall 2027")

# Explicit co-op / internship month durations (4, 8, 12, 16 months)
_DURATION_MONTHS_GROUP_RE = re.compile(
    r"\b((?:4|8|12|16)(?:\s*(?:/|-|–|—|\bor\b|\bto\b|,)\s*(?:4|8|12|16))*)"
    r"[\s-]*months?\b",
    re.IGNORECASE,
)
_MONTH_NUM_RE = re.compile(r"\b(4|8|12|16)\b")

# Currency prefixes and suffixes for pay extraction
_CURR_PREFIX = r"(?:(?P<curr_pre>CAD|USD|CA\$|C\$|US\$)\s*\$?|\$)"
_CURR_PREFIX_OPT = r"(?:(?:CAD|USD|CA\$|C\$|US\$)\s*\$?|\$)?"
_CURR_SUFFIX = r"(?:\s*(?P<curr_post>CAD|USD)\b)?"

_PAY_HOURLY_RANGE_RE = re.compile(
    rf"{_CURR_PREFIX}\s*(?P<min>\d{{2,3}}(?:\.\d{{1,2}})?)\s*"
    rf"(?:[-–—]|\bto\b)\s*{_CURR_PREFIX_OPT}\s*(?P<max>\d{{2,3}}(?:\.\d{{1,2}})?)"
    rf"\s*(?:/|\s*per\s*)(?:hr|hour)\b{_CURR_SUFFIX}",
    re.IGNORECASE,
)
_PAY_HOURLY_SINGLE_RE = re.compile(
    rf"{_CURR_PREFIX}\s*(?P<val>\d{{2,3}}(?:\.\d{{1,2}})?)"
    rf"\s*(?:/|\s*per\s*)(?:hr|hour)\b{_CURR_SUFFIX}",
    re.IGNORECASE,
)
_PAY_YEARLY_K_RANGE_RE = re.compile(
    rf"{_CURR_PREFIX}\s*(?P<min>\d{{2,3}}(?:\.\d{{1,2}})?)\s*[kK]\s*"
    rf"(?:[-–—]|\bto\b)\s*{_CURR_PREFIX_OPT}\s*(?P<max>\d{{2,3}}(?:\.\d{{1,2}})?)\s*[kK]"
    rf"(?:\s*(?:/|\s*per\s*)?(?:yr|year|annually|p\.?a\.?)\b)?{_CURR_SUFFIX}",
    re.IGNORECASE,
)
_PAY_YEARLY_K_SINGLE_RE = re.compile(
    rf"{_CURR_PREFIX}\s*(?P<val>\d{{2,3}}(?:\.\d{{1,2}})?)\s*[kK]"
    rf"\s*(?:/|\s*per\s*)(?:yr|year|annually)\b{_CURR_SUFFIX}",
    re.IGNORECASE,
)
_PAY_YEARLY_FULL_RANGE_RE = re.compile(
    rf"{_CURR_PREFIX}\s*(?P<min>\d{{2,3}},\d{{3}})\s*"
    rf"(?:[-–—]|\bto\b)\s*{_CURR_PREFIX_OPT}\s*(?P<max>\d{{2,3}},\d{{3}})"
    rf"(?:\s*(?:/|\s*per\s*)?(?:yr|year|annually)\b)?{_CURR_SUFFIX}",
    re.IGNORECASE,
)
_PAY_YEARLY_FULL_SINGLE_RE = re.compile(
    rf"{_CURR_PREFIX}\s*(?P<val>\d{{2,3}},\d{{3}})"
    rf"\s*(?:/|\s*per\s*)(?:yr|year|annually)\b{_CURR_SUFFIX}",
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

_EMPLOYMENT_TYPE_MAP: dict[str, PositionType] = {
    "intern": PositionType.INTERN,
    "internship": PositionType.INTERN,
    "co-op": PositionType.INTERN,
    "coop": PositionType.INTERN,
    "new_grad": PositionType.NEW_GRAD,
    "new grad": PositionType.NEW_GRAD,
    "new-grad": PositionType.NEW_GRAD,
    "entry_level": PositionType.NEW_GRAD,
    "entry-level": PositionType.NEW_GRAD,
    "full_time": PositionType.FULL_TIME,
    "full-time": PositionType.FULL_TIME,
    "full time": PositionType.FULL_TIME,
    "permanent": PositionType.FULL_TIME,
    "part_time": PositionType.PART_TIME,
    "part-time": PositionType.PART_TIME,
    "part time": PositionType.PART_TIME,
    "contract": PositionType.CONTRACT,
    "contractor": PositionType.CONTRACT,
    "temporary": PositionType.CONTRACT,
    "freelance": PositionType.CONTRACT,
}

_WORKPLACE_TYPE_MAP: dict[str, WorkType] = {
    "remote": WorkType.REMOTE,
    "wfh": WorkType.REMOTE,
    "hybrid": WorkType.HYBRID,
    "onsite": WorkType.ONSITE,
    "on-site": WorkType.ONSITE,
    "on_site": WorkType.ONSITE,
    "on site": WorkType.ONSITE,
    "in-office": WorkType.ONSITE,
    "in_office": WorkType.ONSITE,
    "in-person": WorkType.ONSITE,
    "in_person": WorkType.ONSITE,
}


class DeterministicExtraction(BaseModel):
    """Structured output from Stage 1 deterministic rules and ATS preservation."""

    role: str | None = None
    position_type: PositionType = PositionType.UNKNOWN
    work_type: WorkType = WorkType.UNKNOWN
    duration: str | None = None
    location: str | None = None
    is_internship: bool = False
    terms: list[str] = Field(default_factory=list)
    duration_months: list[int] = Field(default_factory=list)
    pay_min: float | None = None
    pay_max: float | None = None
    pay_currency: str | None = None
    pay_period: str | None = None
    pay_raw: str | None = None

    def to_enriched_fields(self) -> EnrichedFields:
        """Convert to the core EnrichedFields contract."""
        return EnrichedFields(
            role=self.role,
            position_type=self.position_type,
            work_type=self.work_type,
            duration=self.duration,
            location=self.location,
        )


def normalize_ats_employment_type(value: str | None) -> PositionType | None:
    """Normalize an ATS employment_type string into a PositionType if recognized."""
    if not value:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    mapped = _EMPLOYMENT_TYPE_MAP.get(cleaned)
    if mapped is not None:
        return mapped
    if _INTERN_RE.search(cleaned):
        return PositionType.INTERN
    if _NEW_GRAD_RE.search(cleaned):
        return PositionType.NEW_GRAD
    if _CONTRACT_RE.search(cleaned):
        return PositionType.CONTRACT
    if _PART_TIME_RE.search(cleaned):
        return PositionType.PART_TIME
    if _FULL_TIME_RE.search(cleaned):
        return PositionType.FULL_TIME
    return None


def normalize_ats_workplace_type(value: str | None) -> WorkType | None:
    """Normalize an ATS workplace_type string into a WorkType if recognized."""
    if not value:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    return _WORKPLACE_TYPE_MAP.get(cleaned)


def extract_terms(text: str) -> list[str]:
    """Extract canonical 2027 internship terms (Winter 2027, Summer 2027, Fall 2027)."""
    found: set[str] = set()
    for match in _TERM_MULTI_RE.finditer(text):
        seasons_part = match.group(1)
        for season_match in _SEASON_TOKEN_RE.finditer(seasons_part):
            token = season_match.group(1).lower()
            if token == "winter":
                found.add("Winter 2027")
            elif token == "summer":
                found.add("Summer 2027")
            elif token in ("fall", "autumn"):
                found.add("Fall 2027")
    return [term for term in _CANONICAL_TERMS if term in found]


def extract_duration_months(text: str) -> list[int]:
    """Extract explicit internship/co-op month durations (4, 8, 12, 16)."""
    found: set[int] = set()
    for match in _DURATION_MONTHS_GROUP_RE.finditer(text):
        nums_part = match.group(1)
        for num_match in _MONTH_NUM_RE.finditer(nums_part):
            found.add(int(num_match.group(1)))
    return sorted(found)


def _normalize_currency(pre: str | None, post: str | None) -> str | None:
    for token in (pre, post):
        if not token:
            continue
        upper = token.strip().upper()
        if upper in ("CAD", "C$", "CA$"):
            return "CAD"
        if upper in ("USD", "US$"):
            return "USD"
    return None


def _parse_number(raw: str, *, scale: float = 1.0) -> float:
    return float(raw.replace(",", "")) * scale


def extract_pay_range(
    text: str,
) -> tuple[float | None, float | None, str | None, str | None, str | None]:
    """Extract (pay_min, pay_max, pay_currency, pay_period, pay_raw) from text."""
    patterns: list[tuple[re.Pattern[str], str, float, bool]] = [
        (_PAY_HOURLY_RANGE_RE, "hour", 1.0, True),
        (_PAY_YEARLY_K_RANGE_RE, "year", 1000.0, True),
        (_PAY_YEARLY_FULL_RANGE_RE, "year", 1.0, True),
        (_PAY_HOURLY_SINGLE_RE, "hour", 1.0, False),
        (_PAY_YEARLY_K_SINGLE_RE, "year", 1000.0, False),
        (_PAY_YEARLY_FULL_SINGLE_RE, "year", 1.0, False),
    ]
    for pattern, period, scale, is_range in patterns:
        match = pattern.search(text)
        if not match:
            continue
        currency = _normalize_currency(
            match.groupdict().get("curr_pre"),
            match.groupdict().get("curr_post"),
        )
        raw_str = match.group(0).strip()
        if is_range:
            low = _parse_number(match.group("min"), scale=scale)
            high = _parse_number(match.group("max"), scale=scale)
            if low > high:
                low, high = high, low
            return low, high, currency, period, raw_str
        val = _parse_number(match.group("val"), scale=scale)
        return val, val, currency, period, raw_str
    return None, None, None, None, None


def extract_deterministic_details(
    title: str,
    raw_description: str,
    location: str | None = None,
    *,
    employment_type: str | None = None,
    workplace_type: str | None = None,
    pay_min: float | None = None,
    pay_max: float | None = None,
    pay_currency: str | None = None,
    pay_period: str | None = None,
    pay_raw: str | None = None,
) -> DeterministicExtraction:
    """Extract normalized fields, terms, durations, and pay while preserving valid ATS fields."""
    clean_title = html_to_text(title, collapse_whitespace=True)
    clean_location = html_to_text(location, collapse_whitespace=True) if location else None
    if clean_location == "":
        clean_location = None
    clean_description = html_to_text(raw_description)

    combined = f"{clean_title}\n{clean_location or ''}\n{clean_description}"

    # Preserve valid ATS employment_type when present
    ats_position = normalize_ats_employment_type(employment_type)
    if ats_position is not None:
        position_type = ats_position
    else:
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

    # Preserve valid ATS workplace_type when present
    ats_work_type = normalize_ats_workplace_type(workplace_type)
    if ats_work_type is not None:
        work_type = ats_work_type
    else:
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

    terms = extract_terms(combined)
    duration_months = extract_duration_months(combined)
    if duration is None and duration_months:
        duration = f"{duration_months[0]}-month"

    role: str | None = None
    for pattern, label in _ROLE_KEYWORDS:
        if pattern.search(clean_title):
            role = label
            break

    # Preserve ATS pay fields when present; otherwise fall back to regex pay extraction
    if pay_min is not None or pay_max is not None:
        resolved_pay_min = pay_min
        resolved_pay_max = pay_max
        resolved_pay_currency = pay_currency
        resolved_pay_period = pay_period
        resolved_pay_raw = pay_raw
    else:
        (
            resolved_pay_min,
            resolved_pay_max,
            resolved_pay_currency,
            resolved_pay_period,
            resolved_pay_raw,
        ) = extract_pay_range(combined)
        if resolved_pay_raw is None and pay_raw is not None:
            resolved_pay_raw = pay_raw

    return DeterministicExtraction(
        role=role,
        position_type=position_type,
        work_type=work_type,
        duration=duration,
        location=clean_location,
        is_internship=position_type == PositionType.INTERN,
        terms=terms,
        duration_months=duration_months,
        pay_min=resolved_pay_min,
        pay_max=resolved_pay_max,
        pay_currency=resolved_pay_currency,
        pay_period=resolved_pay_period,
        pay_raw=resolved_pay_raw,
    )


def extract_deterministic(
    title: str,
    raw_description: str,
    location: str | None = None,
    *,
    employment_type: str | None = None,
    workplace_type: str | None = None,
) -> EnrichedFields:
    """Extract normalized fields from title, description, and location using regex/keywords."""
    return extract_deterministic_details(
        title,
        raw_description,
        location,
        employment_type=employment_type,
        workplace_type=workplace_type,
    ).to_enriched_fields()
