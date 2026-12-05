"""Batched AI enrichment client for ambiguous or missing job fields."""

from __future__ import annotations

import json
import re
from typing import Any

from applygator.core.html import html_to_text
from applygator.core.http import HttpClient
from applygator.core.schemas import EnrichedFields, JobDetail, PositionType, WorkType
from applygator.enricher.ratelimit import AsyncRateLimiter

_DEFAULT_BASE_URL = "https://api.openai.com/v1"
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_SYSTEM_PROMPT = (
    "You normalize job postings into structured fields. "
    "Given a JSON object with a 'jobs' array, return ONLY a JSON object of the form "
    '{"jobs": [{"id": <int>, "role": <string|null>, '
    '"position_type": "intern"|"new_grad"|"full_time"|"contract"|"part_time"|"unknown", '
    '"work_type": "remote"|"hybrid"|"onsite"|"unknown", '
    '"duration": <string|null>, "location": <string|null>}]}. '
    "Preserve each job's integer id and use null or \"unknown\" when a field cannot be inferred."
)


def _clean_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _coerce_position_type(value: Any) -> PositionType | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    try:
        return PositionType(normalized)
    except ValueError:
        return None


def _coerce_work_type(value: Any) -> WorkType | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    try:
        return WorkType(normalized)
    except ValueError:
        return None


def _extract_message_content(response: Any) -> str:
    if not isinstance(response, dict):
        raise ValueError("AI response must be a JSON object")
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("AI response missing non-empty 'choices'")
    first = choices[0]
    if not isinstance(first, dict):
        raise ValueError("AI response choice must be an object")
    message = first.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("AI response missing message content string")
    return str(message["content"])


def _parse_ai_items(content: str) -> list[dict[str, Any]]:
    cleaned = _CODE_FENCE_RE.sub("", content.strip()).strip()
    parsed = json.loads(cleaned)
    if isinstance(parsed, dict) and isinstance(parsed.get("jobs"), list):
        return [item for item in parsed["jobs"] if isinstance(item, dict)]
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    raise ValueError("AI response content must contain a 'jobs' list")


def _merge_fields(base: EnrichedFields, item: dict[str, Any]) -> EnrichedFields:
    ai_role = _clean_str(item.get("role"))
    ai_position_type = _coerce_position_type(item.get("position_type"))
    ai_work_type = _coerce_work_type(item.get("work_type"))
    ai_duration = _clean_str(item.get("duration"))
    ai_location = _clean_str(item.get("location"))

    role = base.role if base.role is not None else ai_role

    position_type = base.position_type
    if position_type in (None, PositionType.UNKNOWN) and ai_position_type is not None:
        position_type = ai_position_type

    work_type = base.work_type
    if work_type in (None, WorkType.UNKNOWN) and ai_work_type is not None:
        work_type = ai_work_type

    duration = base.duration if base.duration is not None else ai_duration
    location = base.location if base.location is not None else ai_location

    return EnrichedFields(
        role=role,
        position_type=position_type,
        work_type=work_type,
        duration=duration,
        location=location,
    )


class AIEnricher:
    """Optional batched AI enricher using a user-supplied API key."""

    def __init__(
        self,
        api_key: str | None,
        model: str = "gpt-4o-mini",
        *,
        base_url: str = _DEFAULT_BASE_URL,
        timeout: float = 30.0,
        max_description_chars: int = 2000,
        rpm: float = 0.0,
        rate_limiter: AsyncRateLimiter | None = None,
        http_client: HttpClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._base_url = base_url
        self._timeout = timeout
        self._max_description_chars = max_description_chars
        self._rate_limiter = rate_limiter or AsyncRateLimiter(rpm)
        self._http_client = http_client

    @property
    def is_enabled(self) -> bool:
        return bool(self._api_key and self._api_key.strip())

    def _build_request_payload(
        self,
        jobs: list[JobDetail],
        partial: dict[int, EnrichedFields],
    ) -> dict[str, Any]:
        batch_items: list[dict[str, Any]] = []
        for job in jobs:
            current = partial.get(job.id, EnrichedFields())
            clean_desc = html_to_text(job.raw_description, collapse_whitespace=True)
            if len(clean_desc) > self._max_description_chars:
                clean_desc = clean_desc[: self._max_description_chars]
            batch_items.append(
                {
                    "id": job.id,
                    "title": html_to_text(job.title, collapse_whitespace=True),
                    "location": job.location,
                    "description": clean_desc,
                    "known": {
                        "role": current.role,
                        "position_type": (
                            current.position_type.value if current.position_type else None
                        ),
                        "work_type": current.work_type.value if current.work_type else None,
                        "duration": current.duration,
                    },
                }
            )

        return {
            "model": self._model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({"jobs": batch_items})},
            ],
        }

    async def enrich_batch(
        self,
        jobs: list[JobDetail],
        partial: dict[int, EnrichedFields],
    ) -> dict[int, EnrichedFields]:
        """Enrich missing/ambiguous fields in a single batched AI call.

        When no API key is configured, returns the deterministic partial results unchanged.
        """
        merged = dict(partial)
        if not self.is_enabled or not jobs:
            return merged

        url = f"{self._base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = self._build_request_payload(jobs, merged)
        await self._rate_limiter.acquire()

        if self._http_client is not None:
            response = await self._http_client.post_json(
                url, json_body=payload, headers=headers
            )
        else:
            async with HttpClient(timeout=self._timeout) as client:
                response = await client.post_json(
                    url, json_body=payload, headers=headers
                )

        content = _extract_message_content(response)
        items = _parse_ai_items(content)

        requested_ids = {job.id for job in jobs}
        for item in items:
            raw_id = item.get("id")
            if isinstance(raw_id, bool) or not isinstance(raw_id, int):
                continue
            if raw_id not in requested_ids:
                continue
            base = merged.get(raw_id, EnrichedFields())
            merged[raw_id] = _merge_fields(base, item)

        return merged
