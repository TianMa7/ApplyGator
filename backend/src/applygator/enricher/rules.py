"""Stage 1 deterministic ATS metadata preservation, pay-range extraction, and pre-gate."""

from __future__ import annotations

import re

from pydantic import BaseModel

from applygator.core.html import html_to_text
from applygator.core.schemas import EnrichedFields, WorkType

STAGE1_PREGATE_MODEL_VERSION = "stage1-pregate"

_ATS_INTERN_RE = re.compile(r"\b(intern|internship|co-?op)\b", re.IGNORECASE)

_ATS_INTERN_EXACT: frozenset[str] = frozenset({"intern", "internship", "co-op", "coop"})

# High-recall student/intern/co-op/campus signals: if ANY match in title, department, or team,
# the Stage 1 pre-gate MUST route the posting to Stage 2A DecisionEnricher.
_STUDENT_INTERN_SIGNAL_RE = re.compile(
    r"\b("
    r"interns?|internships?|"
    r"co-?ops?|co\s+op|"
    r"students?|"
    r"campus|university|"
    r"early[\s-]+(?:career|talent)|emerging[\s-]+talent|"
    r"undergrad(?:uate)?s?|"
    r"(?:grad(?:uate)?|masters?|m\.?s\.?|ph\.?d\.?)\s+(?:student|candidate|intern|fellow|researcher|placement)|"
    r"apprentices?(?:hip)?|trainees?|fellows?(?:hip)?|"
    r"placements?|work[\s-]+term|rotational|"
    r"summer|winter|fall|autumn|spring|"
    r"stagiaires?|werkstudent(?:en|in)?|praktikum|praktikant(?:en|in)?"
    r")\b",
    re.IGNORECASE,
)

# Clear senior/leadership/executive title indicators for Stage 1 fast-skip (only evaluated
# when ATS employment_type is not intern and title/department/team have zero student signals).
_OBVIOUS_SENIOR_TITLE_RE = re.compile(
    r"(?:"
    r"\bsenior\b|"
    r"\bsr\.?(?=\s|$|[-/,)])|"
    r"\bstaff\b|"
    r"\bprincipal\b|"
    r"\bdistinguished\b|"
    r"\bdirector\b|"
    r"\b(?:s|e|a)?vp\b|"
    r"\bvice[\s-]+president\b|"
    r"\bhead\s+of\b|"
    r"\bchief\s+[a-z]+\s+officer\b|"
    r"\b(?:ceo|cto|cfo|coo|cio|ciso|cmo|cpo|cro)\b|"
    r"\bmanager\b|"
    r"\barchitect\b|"
    r"\bpresident\b|"
    r"\bsupervisor\b|"
    r"\bsuperintendent\b|"
    r"\bgeneral\s+counsel\b|"
    r"\b(?:tech(?:nical)?|team|engineering|software|hardware|robotics|firmware|"
    r"mechanical|electrical|product|design|project|program|qa|security|data|"
    r"ml|ai|platform|systems?)\s+lead\b|"
    r"\blead\s+(?:[a-z]+\s+){0,2}(?:engineer|developer|architect|scientist|researcher|"
    r"manager|designer|analyst|specialist|consultant|recruiter|counsel|technician|"
    r"machinist|operator)\b|"
    r"\b(?:engineer|developer|scientist|researcher|architect|analyst|designer|"
    r"specialist|technician)\s+(?:iii|iv|v|vi|[3-9])\b"
    r")",
    re.IGNORECASE,
)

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


class DeterministicExtraction(BaseModel):
    """Structured output from Stage 1 ATS metadata preservation and pay extraction."""

    location: str | None = None
    workplace_type: WorkType | None = None
    pay_min: float | None = None
    pay_max: float | None = None
    pay_currency: str | None = None
    pay_period: str | None = None
    pay_raw: str | None = None

    def to_enriched_fields(self) -> EnrichedFields:
        """Convert to the core EnrichedFields contract."""
        return EnrichedFields(
            location=self.location,
            workplace_type=self.workplace_type,
            pay_min=self.pay_min,
            pay_max=self.pay_max,
            pay_currency=self.pay_currency,
            pay_period=self.pay_period,
            pay_raw=self.pay_raw,
        )


def is_ats_internship(value: str | None) -> bool:
    """Return True if a structured ATS employment_type explicitly denotes an internship/co-op."""
    if not value:
        return False
    cleaned = value.strip().lower()
    if not cleaned:
        return False
    return cleaned in _ATS_INTERN_EXACT or bool(_ATS_INTERN_RE.search(cleaned))


def should_skip_decision_pregate(
    title: str,
    *,
    department: str | None = None,
    team: str | None = None,
    employment_type: str | None = None,
) -> bool:
    """High-recall Stage 1 pre-gate before Stage 2A `DecisionEnricher`.

    Returns True ONLY when:
    1. ATS `employment_type` does not indicate an internship/co-op,
    2. `title`, `department`, and `team` contain zero student/intern/co-op/campus signals, and
    3. `title` clearly indicates a senior, leadership, or permanent role.

    All ambiguous, generic, student, co-op, or ATS-intern postings return False so they
    continue to `DecisionEnricher` as usual.
    """
    if is_ats_internship(employment_type):
        return False

    clean_title = html_to_text(title, collapse_whitespace=True)
    if not clean_title:
        return False

    clean_department = html_to_text(department, collapse_whitespace=True) if department else ""
    clean_team = html_to_text(team, collapse_whitespace=True) if team else ""

    for text in (clean_title, clean_department, clean_team):
        if text and _STUDENT_INTERN_SIGNAL_RE.search(text):
            return False

    return bool(_OBVIOUS_SENIOR_TITLE_RE.search(clean_title))


def normalize_ats_workplace_type(value: str | None) -> WorkType | None:
    """Normalize an ATS workplace_type string into a WorkType if recognized."""
    if not value:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    return _WORKPLACE_TYPE_MAP.get(cleaned)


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
    workplace_type: str | None = None,
    pay_min: float | None = None,
    pay_max: float | None = None,
    pay_currency: str | None = None,
    pay_period: str | None = None,
    pay_raw: str | None = None,
) -> DeterministicExtraction:
    """Preserve structured ATS metadata and extract pay ranges deterministically."""
    clean_title = html_to_text(title, collapse_whitespace=True)
    clean_location = html_to_text(location, collapse_whitespace=True) if location else None
    if clean_location == "":
        clean_location = None
    clean_description = html_to_text(raw_description)

    combined = f"{clean_title}\n{clean_location or ''}\n{clean_description}"
    resolved_workplace = normalize_ats_workplace_type(workplace_type)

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
        location=clean_location,
        workplace_type=resolved_workplace,
        pay_min=resolved_pay_min,
        pay_max=resolved_pay_max,
        pay_currency=resolved_pay_currency,
        pay_period=resolved_pay_period,
        pay_raw=resolved_pay_raw,
    )
