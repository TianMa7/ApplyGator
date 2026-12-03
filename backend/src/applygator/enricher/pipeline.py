"""Hybrid 3-stage enrichment pipeline: deterministic rules -> decision model -> generative AI."""

from __future__ import annotations

import asyncio
import logging

from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    JobDetail,
    PositionType,
    WorkType,
)
from applygator.core.storage import StorageRepository
from applygator.enricher.ai import AIEnricher
from applygator.enricher.decision import DecisionEnricher, DecisionResult
from applygator.enricher.rules import DeterministicExtraction, extract_deterministic_details

logger = logging.getLogger(__name__)

_DISCIPLINE_TO_ROLE: dict[str, str] = {
    "robotics": "Robotics",
    "mechatronics": "Mechatronics",
    "mechanical": "Mechanical Engineering",
    "electrical": "Electrical Engineering",
    "firmware": "Firmware",
    "software": "Software Engineering",
}


def _needs_ai(fields: EnrichedFields) -> bool:
    return (
        fields.role is None
        or fields.position_type in (None, PositionType.UNKNOWN)
        or fields.work_type in (None, WorkType.UNKNOWN)
    )


def _merge_decision_fields(base: EnrichedFields, decision: DecisionResult) -> EnrichedFields:
    """Merge Stage 2A decision output into Stage 1 fields without clobbering ATS/rules values."""
    position_type = base.position_type
    if decision.is_internship and position_type in (None, PositionType.UNKNOWN):
        position_type = PositionType.INTERN

    work_type = base.work_type
    if work_type in (None, WorkType.UNKNOWN) and decision.workplace_type is not None:
        work_type = decision.workplace_type

    duration = base.duration
    if duration is None and decision.duration_months:
        if len(decision.duration_months) == 1:
            duration = f"{decision.duration_months[0]}-month"
        else:
            joined = "/".join(str(m) for m in decision.duration_months)
            duration = f"{joined}-month"

    role = base.role
    if role is None and decision.disciplines:
        role = _DISCIPLINE_TO_ROLE.get(decision.disciplines[0])

    return EnrichedFields(
        role=role,
        position_type=position_type,
        work_type=work_type,
        duration=duration,
        location=base.location,
        is_internship=decision.is_internship,
        internship_probability=decision.internship_probability,
        internship_terms=list(dict.fromkeys([*base.internship_terms, *decision.terms])),
        duration_months=sorted(set(base.duration_months) | set(decision.duration_months)),
        disciplines=list(decision.disciplines),
        pay_min=base.pay_min,
        pay_max=base.pay_max,
        pay_currency=base.pay_currency,
        pay_period=base.pay_period,
        pay_raw=base.pay_raw,
        decision_model_version=decision.decision_model_version,
    )


class EnrichmentPipeline:
    """Pulls pending/retryable jobs and runs Stage 1 rules, Stage 2A decision, Stage 2B AI."""

    def __init__(
        self,
        repository: StorageRepository,
        ai_enricher: AIEnricher,
        batch_size: int = 20,
        decision_enricher: DecisionEnricher | None = None,
    ) -> None:
        self._repo = repository
        self._ai = ai_enricher
        self._batch_size = batch_size
        self._decision = decision_enricher
        self._last_decisions: dict[int, DecisionResult] = {}
        self._last_deterministic: dict[int, DeterministicExtraction] = {}

    @property
    def last_decisions(self) -> dict[int, DecisionResult]:
        """Most recent Stage 2A DecisionResult objects keyed by job ID."""
        return dict(self._last_decisions)

    @property
    def last_deterministic(self) -> dict[int, DeterministicExtraction]:
        """Most recent Stage 1 DeterministicExtraction objects keyed by job ID."""
        return dict(self._last_deterministic)

    async def run(self) -> int:
        """Process pending and previously failed enrichment jobs and return count updated."""
        processed = 0
        self._last_decisions.clear()
        self._last_deterministic.clear()

        while True:
            batch = await self._repo.get_retryable_enrichment_jobs(limit=self._batch_size)
            if not batch:
                break

            partial: dict[int, EnrichedFields] = {}
            needs_ai_jobs: list[JobDetail] = []
            decision_enabled = self._decision is not None and self._decision.is_enabled

            for job in batch:
                # Stage 1: Deterministic rules + ATS preservation
                det = await asyncio.to_thread(
                    extract_deterministic_details,
                    job.title,
                    job.raw_description,
                    job.location,
                    employment_type=job.employment_type,
                    workplace_type=job.workplace_type,
                    pay_min=job.pay_min,
                    pay_max=job.pay_max,
                    pay_currency=job.pay_currency,
                    pay_period=job.pay_period,
                    pay_raw=job.pay_raw,
                )
                self._last_deterministic[job.id] = det
                fields = det.to_enriched_fields()

                # Stage 2A: Optional Gemini DecisionEnricher
                if decision_enabled and self._decision is not None:
                    decision = await self._decision.evaluate(
                        title=job.title,
                        raw_description=job.raw_description,
                        company=job.company_id,
                        location=det.location,
                        employment_type=job.employment_type,
                        workplace_type=job.workplace_type,
                        department=job.department,
                        pay_min=det.pay_min,
                    )
                    if decision is not None:
                        self._last_decisions[job.id] = decision
                        fields = _merge_decision_fields(fields, decision)
                        if decision.should_escalate_to_generative:
                            needs_ai_jobs.append(job)
                    elif _needs_ai(fields):
                        # Graceful fallback when DecisionEnricher degrades on API error
                        needs_ai_jobs.append(job)
                elif _needs_ai(fields):
                    # Backward-compatible path when DecisionEnricher is disabled
                    needs_ai_jobs.append(job)

                partial[job.id] = fields

            # Stage 2B: Optional generative AI enrichment
            ai_failed = False
            if needs_ai_jobs and self._ai.is_enabled:
                try:
                    updated = await self._ai.enrich_batch(needs_ai_jobs, partial)
                    partial.update(updated)
                except Exception:
                    logger.exception(
                        "AI enrichment batch failed; persisting deterministic fields "
                        "and keeping %d ambiguous job(s) retryable",
                        len(needs_ai_jobs),
                    )
                    ai_failed = True

            needs_ai_ids = {job.id for job in needs_ai_jobs}
            for job in batch:
                status = (
                    EnrichmentStatus.FAILED
                    if ai_failed and job.id in needs_ai_ids
                    else EnrichmentStatus.DONE
                )
                job_fields = partial[job.id]
                await self._repo.apply_enrichment(job.id, job_fields, status)

                job_decision = self._last_decisions.get(job.id)
                job_det = self._last_deterministic[job.id]
                combined_terms = list(
                    dict.fromkeys(
                        [
                            *job_det.terms,
                            *(job_decision.terms if job_decision is not None else []),
                            *job_fields.internship_terms,
                        ]
                    )
                )
                combined_durations = sorted(
                    set(job_det.duration_months)
                    | set(job_decision.duration_months if job_decision is not None else [])
                    | set(job_fields.duration_months)
                )
                combined_disciplines = (
                    list(job_decision.disciplines)
                    if job_decision is not None
                    else list(job_fields.disciplines)
                )

                fallback_workplace: str | None = None
                if (
                    job_decision is not None
                    and job_decision.workplace_type not in (None, WorkType.UNKNOWN)
                ):
                    fallback_workplace = job_decision.workplace_type.value
                elif job_fields.work_type not in (None, WorkType.UNKNOWN):
                    fallback_workplace = job_fields.work_type.value

                fallback_pay_min = (
                    job_fields.pay_min if job_fields.pay_min is not None else job_det.pay_min
                )
                fallback_pay_max = (
                    job_fields.pay_max if job_fields.pay_max is not None else job_det.pay_max
                )
                fallback_pay_currency = (
                    job_fields.pay_currency
                    if job_fields.pay_currency is not None
                    else job_det.pay_currency
                )
                fallback_pay_period = (
                    job_fields.pay_period
                    if job_fields.pay_period is not None
                    else job_det.pay_period
                )
                fallback_pay_raw = (
                    job_fields.pay_raw if job_fields.pay_raw is not None else job_det.pay_raw
                )

                has_v12_payload = (
                    job_decision is not None
                    or bool(combined_terms)
                    or bool(combined_durations)
                    or bool(combined_disciplines)
                    or fallback_workplace is not None
                    or fallback_pay_min is not None
                    or fallback_pay_max is not None
                    or fallback_pay_currency is not None
                    or fallback_pay_period is not None
                    or fallback_pay_raw is not None
                )
                if has_v12_payload:
                    await self._repo.apply_decision_enrichment(
                        job.id,
                        is_internship=(
                            job_decision.is_internship
                            if job_decision is not None
                            else job_fields.is_internship
                        ),
                        internship_probability=(
                            job_decision.internship_probability
                            if job_decision is not None
                            else job_fields.internship_probability
                        ),
                        internship_terms=combined_terms if combined_terms else (
                            [] if job_decision is not None else None
                        ),
                        duration_months=combined_durations if combined_durations else (
                            [] if job_decision is not None else None
                        ),
                        disciplines=combined_disciplines if combined_disciplines else (
                            [] if job_decision is not None else None
                        ),
                        decision_model_version=(
                            job_decision.decision_model_version
                            if job_decision is not None
                            else job_fields.decision_model_version
                        ),
                        workplace_type=fallback_workplace,
                        pay_min=fallback_pay_min,
                        pay_max=fallback_pay_max,
                        pay_currency=fallback_pay_currency,
                        pay_period=fallback_pay_period,
                        pay_raw=fallback_pay_raw,
                        enrichment_status=status,
                    )

                processed += 1

            if ai_failed or len(batch) < self._batch_size:
                break

        return processed
