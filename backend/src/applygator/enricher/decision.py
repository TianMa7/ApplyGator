"""Stage 2A decision-model enricher backed by Gemini Decisions API (`gemini-decision-1`)."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from applygator.core.html import html_to_text
from applygator.core.schemas import WorkType
from applygator.enricher.ratelimit import AsyncRateLimiter
from applygator.enricher.rules import (
    is_ats_internship,
    normalize_ats_workplace_type,
)

logger = logging.getLogger(__name__)

DEFAULT_DECISION_MODEL = "gemini-decision-1"
DEFAULT_INTERNSHIP_THRESHOLD = 0.25
TERM_THRESHOLD = 0.50
DURATION_THRESHOLD = 0.50
DISCIPLINE_THRESHOLD = 0.45
WORKPLACE_CONFIDENCE_THRESHOLD = 0.70
COUNTRY_CONFIDENCE_THRESHOLD = 0.60
US_CITIZEN_REQUIRED_THRESHOLD = 0.50
ESCALATE_PAY_THRESHOLD = 0.40
ESCALATE_DATES_THRESHOLD = 0.60


@dataclass(frozen=True)
class DecisionQuestion:
    """Single atomic question submitted to `gemini-decision-1`."""

    key: str
    question_type: Literal["noul", "choice"]
    question: str
    choices: tuple[str, ...] = ()

    def to_api_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.key,
            "type": self.question_type,
            "question": self.question,
        }
        if self.question_type == "choice" and self.choices:
            payload["choices"] = list(self.choices)
        return payload

    def to_create_question_dict(self) -> dict[str, Any]:
        """Serialize into the `google-genai` `decisions.create()` Question schema."""
        if self.question_type == "choice":
            return {
                "type": "choice",
                "instructions": self.question,
                "criteria": {choice: choice for choice in self.choices},
            }
        return {
            "type": "noul",
            "instructions": self.question,
        }


# 20 atomic calibrated questions covering internship classification, 2027/rolling terms,
# co-op durations, engineering disciplines, workplace mode, country, US citizenship/ITAR,
# and generative escalation signals.
APPLYGATOR_QUESTIONS: tuple[DecisionQuestion, ...] = (
    DecisionQuestion(
        key="is_internship",
        question_type="noul",
        question=(
            "Is this job posting for an internship, co-op, or student placement "
            "(rather than a permanent full-time, new-grad, or senior role)?"
        ),
    ),
    DecisionQuestion(
        key="term_winter_2027",
        question_type="noul",
        question="Does this posting apply to the Winter 2027 (Jan-Apr 2027) term?",
    ),
    DecisionQuestion(
        key="term_summer_2027",
        question_type="noul",
        question="Does this posting apply to the Summer 2027 (May-Aug 2027) term?",
    ),
    DecisionQuestion(
        key="term_fall_2027",
        question_type="noul",
        question="Does this posting apply to the Fall 2027 (Sep-Dec 2027) term?",
    ),
    DecisionQuestion(
        key="term_rolling",
        question_type="noul",
        question=(
            "Does this posting accept rolling, year-round, or flexible-start "
            "internship/co-op applications (rather than only a single fixed academic term)?"
        ),
    ),
    DecisionQuestion(
        key="dur_4m",
        question_type="noul",
        question=(
            "Does this posting support a 4-month (or ~10-16 week / single academic term) "
            "duration? Answer yes for standard single-term seasonal internships "
            "(e.g., Winter, Summer, or Fall internships) unless the posting requires "
            "a longer 8-, 12-, or 16-month commitment."
        ),
    ),
    DecisionQuestion(
        key="dur_8m",
        question_type="noul",
        question="Does this posting support an 8-month duration?",
    ),
    DecisionQuestion(
        key="dur_12m",
        question_type="noul",
        question="Does this posting support a 12-month duration?",
    ),
    DecisionQuestion(
        key="dur_16m",
        question_type="noul",
        question="Does this posting support a 16-month duration?",
    ),
    DecisionQuestion(
        key="disc_robotics",
        question_type="noul",
        question="Is this role primarily in robotics, autonomy, or controls engineering?",
    ),
    DecisionQuestion(
        key="disc_mechatronics",
        question_type="noul",
        question="Is this role primarily in mechatronics or electromechanical systems?",
    ),
    DecisionQuestion(
        key="disc_mechanical",
        question_type="noul",
        question="Is this role primarily in mechanical engineering or CAD/hardware design?",
    ),
    DecisionQuestion(
        key="disc_electrical",
        question_type="noul",
        question="Is this role primarily in electrical, PCB, or electronics engineering?",
    ),
    DecisionQuestion(
        key="disc_firmware",
        question_type="noul",
        question="Is this role primarily in firmware or embedded systems engineering?",
    ),
    DecisionQuestion(
        key="disc_software",
        question_type="noul",
        question="Is this role primarily in software engineering or computer science?",
    ),
    DecisionQuestion(
        key="workplace_type",
        question_type="choice",
        question="What is the workplace attendance model for this role?",
        choices=("onsite", "hybrid", "remote", "unknown"),
    ),
    DecisionQuestion(
        key="country",
        question_type="choice",
        question=(
            "Which country is this job posting primarily located in? "
            "Choose CA for Canada, US for United States, or Other for any other country "
            "or when the country cannot be determined."
        ),
        choices=("CA", "US", "Other"),
    ),
    DecisionQuestion(
        key="us_citizen_required",
        question_type="noul",
        question=(
            "Does this posting require US citizenship, US permanent residency / US person "
            "status (e.g., ITAR/EAR export control compliance), or a US government "
            "security clearance?"
        ),
    ),
    DecisionQuestion(
        key="mentions_pay",
        question_type="noul",
        question=(
            "Does this posting mention an explicit salary, hourly wage, or compensation range?"
        ),
    ),
    DecisionQuestion(
        key="mentions_specific_dates",
        question_type="noul",
        question=(
            "Does this posting mention specific start dates, end dates, "
            "or application deadline dates?"
        ),
    ),
)

_TERM_KEY_MAP: tuple[tuple[str, str], ...] = (
    ("term_winter_2027", "Winter 2027"),
    ("term_summer_2027", "Summer 2027"),
    ("term_fall_2027", "Fall 2027"),
    ("term_rolling", "Rolling"),
)

_FIXED_SEASONAL_TERMS: frozenset[str] = frozenset(
    {"Winter 2027", "Summer 2027", "Fall 2027"}
)

_DURATION_KEY_MAP: tuple[tuple[str, int], ...] = (
    ("dur_4m", 4),
    ("dur_8m", 8),
    ("dur_12m", 12),
    ("dur_16m", 16),
)

_DISCIPLINE_KEY_MAP: tuple[tuple[str, str], ...] = (
    ("disc_robotics", "robotics"),
    ("disc_mechatronics", "mechatronics"),
    ("disc_mechanical", "mechanical"),
    ("disc_electrical", "electrical"),
    ("disc_firmware", "firmware"),
    ("disc_software", "software"),
)

_COUNTRY_CHOICE_MAP: dict[str, Literal["CA", "US", "Other"]] = {
    "ca": "CA",
    "us": "US",
    "other": "Other",
}

_KNOWN_KEYS: frozenset[str] = frozenset(q.key for q in APPLYGATOR_QUESTIONS)


class DecisionResult(BaseModel):
    """Calibrated classification and routing output from `DecisionEnricher`."""

    is_internship: bool
    internship_probability: float | None = None
    terms: list[str] = Field(default_factory=list)
    duration_months: list[int] = Field(default_factory=list)
    disciplines: list[str] = Field(default_factory=list)
    workplace_type: WorkType | None = None
    workplace_confidence: float | None = None
    country: Literal["CA", "US", "Other"] | None = None
    country_confidence: float | None = None
    us_citizen_required: bool | None = None
    mentions_pay_probability: float = 0.0
    mentions_specific_dates_probability: float = 0.0
    should_escalate_to_generative: bool = False
    decision_model_version: str = DEFAULT_DECISION_MODEL
    raw_probabilities: dict[str, float] = Field(default_factory=dict)


def build_decision_document(
    *,
    title: str,
    raw_description: str,
    company: str | None = None,
    location: str | None = None,
    employment_type: str | None = None,
    department: str | None = None,
    max_description_chars: int = 8000,
) -> str:
    """Build a clean single-document prompt combining metadata and truncated description."""
    clean_title = html_to_text(title, collapse_whitespace=True)
    clean_desc = html_to_text(raw_description)
    if len(clean_desc) > max_description_chars:
        clean_desc = clean_desc[:max_description_chars].rstrip() + "..."

    lines: list[str] = [f"Title: {clean_title}"]
    if company:
        lines.append(f"Company: {company.strip()}")
    if location:
        clean_loc = html_to_text(location, collapse_whitespace=True)
        if clean_loc:
            lines.append(f"Location: {clean_loc}")
    if employment_type:
        lines.append(f"Employment Type (ATS): {employment_type.strip()}")
    if department:
        lines.append(f"Department: {department.strip()}")
    lines.append("")
    lines.append("Description:")
    lines.append(clean_desc)
    return "\n".join(lines)


def _extract_attr_or_key(obj: Any, *names: str) -> Any:
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return None
    for name in names:
        val = getattr(obj, name, None)
        if val is not None:
            return val
    return None


def _coerce_probability(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    prob = float(value)
    if prob < 0.0 or prob > 1.0:
        return None
    return prob


def _parse_response_answers(response: Any) -> dict[str, Any]:
    """Normalize diverse SDK / mock response shapes into a dict keyed by question id."""
    if response is None:
        raise ValueError("Decision API returned None")

    container: Any = None
    if isinstance(response, dict):
        for key in ("answers", "decisions", "results"):
            if key in response:
                container = response[key]
                break
        if container is None:
            # Allow direct mapping of question_id -> answer payload
            if any(k in _KNOWN_KEYS for k in response):
                return {k: v for k, v in response.items() if k in _KNOWN_KEYS}
            raise ValueError("Decision API dict response missing recognized answers")
    else:
        for attr in ("answers", "decisions", "results"):
            val = getattr(response, attr, None)
            if val is not None:
                container = val
                break
        if container is None:
            raise ValueError("Decision API response missing answers/decisions/results")

    parsed: dict[str, Any] = {}
    if isinstance(container, dict):
        for key, val in container.items():
            if isinstance(key, str) and key in _KNOWN_KEYS:
                parsed[key] = val
    elif isinstance(container, list):
        for item in container:
            qid = _extract_attr_or_key(item, "id", "key", "question_id")
            if isinstance(qid, str) and qid in _KNOWN_KEYS:
                parsed[qid] = item
    else:
        raise ValueError("Decision API answers container must be a list or dict")

    if not parsed:
        raise ValueError("Decision API response contained no recognized question answers")
    return parsed


def _parse_noul_prob(entry: Any) -> float | None:
    if isinstance(entry, (int, float)) and not isinstance(entry, bool):
        return _coerce_probability(entry)
    raw = _extract_attr_or_key(entry, "noul", "probability", "yes_probability", "score", "p")
    return _coerce_probability(raw)


def _parse_choice_answer(entry: Any) -> tuple[str | None, float | None]:
    raw_choice = _extract_attr_or_key(entry, "choice", "value", "answer")
    choice = raw_choice.strip().lower() if isinstance(raw_choice, str) else None
    raw_conf = _extract_attr_or_key(entry, "confidence", "probability", "score")
    conf = _coerce_probability(raw_conf)
    return choice, conf


class DecisionEnricher:
    """Required Stage 2A enricher using Google's `gemini-decision-1` calibrated Decisions API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str = DEFAULT_DECISION_MODEL,
        internship_threshold: float = DEFAULT_INTERNSHIP_THRESHOLD,
        max_description_chars: int = 8000,
        rpm: float = 0.0,
        rate_limiter: AsyncRateLimiter | None = None,
        client: Any | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._internship_threshold = internship_threshold
        self._max_description_chars = max_description_chars
        self._rate_limiter = rate_limiter or AsyncRateLimiter(rpm)
        self._client = client

    @property
    def model(self) -> str:
        return self._model

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key or not self._api_key.strip():
            raise RuntimeError(
                "DecisionEnricher requires APPLYGATOR_GEMINI_API_KEY "
                "(or an injected client for offline tests)."
            )
        try:
            genai = importlib.import_module("google.genai")
        except ImportError as exc:
            raise RuntimeError(
                "google-genai package is required for DecisionEnricher."
            ) from exc
        self._client = genai.Client(
            api_key=self._api_key,
            http_options={"api_version": "v1beta"},
        )
        return self._client

    async def _call_decisions(self, client: Any, document: str) -> Any:
        questions_map = {q.key: q.to_create_question_dict() for q in APPLYGATOR_QUESTIONS}

        aio = getattr(client, "aio", None)
        aio_decisions = getattr(aio, "decisions", None) if aio is not None else None
        if aio_decisions is not None and hasattr(aio_decisions, "create"):
            result = aio_decisions.create(
                model=self._model,
                input=document,
                questions=questions_map,
            )
            if inspect.isawaitable(result):
                return await result
            return result

        sync_decisions = getattr(client, "decisions", None)
        if sync_decisions is not None and hasattr(sync_decisions, "create"):
            return await asyncio.to_thread(
                sync_decisions.create,
                model=self._model,
                input=document,
                questions=questions_map,
            )

        questions_payload = [q.to_api_dict() for q in APPLYGATOR_QUESTIONS]
        if aio_decisions is not None and hasattr(aio_decisions, "decide"):
            result = aio_decisions.decide(
                model=self._model,
                contents=document,
                questions=questions_payload,
            )
            if inspect.isawaitable(result):
                return await result
            return result

        if sync_decisions is not None and hasattr(sync_decisions, "decide"):
            return await asyncio.to_thread(
                sync_decisions.decide,
                model=self._model,
                contents=document,
                questions=questions_payload,
            )

        raise AttributeError(
            "Decision client does not expose decisions.create() or decisions.decide()"
        )

    async def evaluate(
        self,
        *,
        title: str,
        raw_description: str,
        company: str | None = None,
        location: str | None = None,
        employment_type: str | None = None,
        workplace_type: str | None = None,
        department: str | None = None,
        pay_min: float | None = None,
    ) -> DecisionResult:
        """Evaluate a single job posting and return calibrated probabilities & routing flags.

        Raises directly if APPLYGATOR_GEMINI_API_KEY is missing, google-genai is
        unavailable, or the Decisions API call / response parsing fails.
        """
        client = self._get_client()

        document = await asyncio.to_thread(
            build_decision_document,
            title=title,
            raw_description=raw_description,
            company=company,
            location=location,
            employment_type=employment_type,
            department=department,
            max_description_chars=self._max_description_chars,
        )

        await self._rate_limiter.acquire()
        response = await self._call_decisions(client, document)
        answers = _parse_response_answers(response)

        raw_probs: dict[str, float] = {}
        for q in APPLYGATOR_QUESTIONS:
            if q.question_type == "noul" and q.key in answers:
                prob = _parse_noul_prob(answers[q.key])
                if prob is not None:
                    raw_probs[q.key] = prob

        # 1. Internship classification (high recall threshold OR ATS employment_type == "intern")
        internship_prob = raw_probs.get("is_internship")
        is_internship = is_ats_internship(employment_type) or (
            internship_prob is not None and internship_prob >= self._internship_threshold
        )

        # 2. Multi-label terms (>= 0.50)
        terms = [
            label
            for key, label in _TERM_KEY_MAP
            if raw_probs.get(key, 0.0) >= TERM_THRESHOLD
        ]

        # 3. Multi-label durations (>= 0.50); infer 4m for single-term seasonal internships
        #    when no explicit duration hit threshold (do not infer for Rolling-only postings)
        duration_months = [
            months
            for key, months in _DURATION_KEY_MAP
            if raw_probs.get(key, 0.0) >= DURATION_THRESHOLD
        ]
        if (
            is_internship
            and not duration_months
            and any(t in _FIXED_SEASONAL_TERMS for t in terms)
        ):
            duration_months = [4]

        # 4. Multi-label disciplines (>= 0.45)
        disciplines = [
            disc
            for key, disc in _DISCIPLINE_KEY_MAP
            if raw_probs.get(key, 0.0) >= DISCIPLINE_THRESHOLD
        ]

        # 5. Workplace type (choice != "unknown" and confidence >= 0.70, only when ATS missing)
        ats_workplace = normalize_ats_workplace_type(workplace_type)
        resolved_workplace: WorkType | None = None
        workplace_conf: float | None = None
        if "workplace_type" in answers:
            choice, conf = _parse_choice_answer(answers["workplace_type"])
            workplace_conf = conf
            if (
                ats_workplace is None
                and choice is not None
                and choice != "unknown"
                and conf is not None
                and conf >= WORKPLACE_CONFIDENCE_THRESHOLD
            ):
                try:
                    resolved_workplace = WorkType(choice)
                except ValueError:
                    resolved_workplace = None

        # 6. Country (choice in CA/US/Other with confidence >= 0.60, decision-model only)
        resolved_country: Literal["CA", "US", "Other"] | None = None
        country_conf: float | None = None
        if "country" in answers:
            c_choice, c_conf = _parse_choice_answer(answers["country"])
            country_conf = c_conf
            if (
                c_choice is not None
                and c_choice in _COUNTRY_CHOICE_MAP
                and c_conf is not None
                and c_conf >= COUNTRY_CONFIDENCE_THRESHOLD
            ):
                resolved_country = _COUNTRY_CHOICE_MAP[c_choice]

        # 7. US citizenship / ITAR / clearance requirement (decision-model only)
        us_citizen_prob = raw_probs.get("us_citizen_required")
        us_citizen_required = (
            us_citizen_prob >= US_CITIZEN_REQUIRED_THRESHOLD
            if us_citizen_prob is not None
            else None
        )

        # 8. Escalation routing to Stage 2B generative AI
        mentions_pay_prob = raw_probs.get("mentions_pay", 0.0)
        mentions_dates_prob = raw_probs.get("mentions_specific_dates", 0.0)
        should_escalate = is_internship and (
            (mentions_pay_prob >= ESCALATE_PAY_THRESHOLD and pay_min is None)
            or mentions_dates_prob >= ESCALATE_DATES_THRESHOLD
        )

        return DecisionResult(
            is_internship=is_internship,
            internship_probability=internship_prob,
            terms=terms,
            duration_months=duration_months,
            disciplines=disciplines,
            workplace_type=resolved_workplace,
            workplace_confidence=workplace_conf,
            country=resolved_country,
            country_confidence=country_conf,
            us_citizen_required=us_citizen_required,
            mentions_pay_probability=mentions_pay_prob,
            mentions_specific_dates_probability=mentions_dates_prob,
            should_escalate_to_generative=should_escalate,
            decision_model_version=self._model,
            raw_probabilities=raw_probs,
        )
