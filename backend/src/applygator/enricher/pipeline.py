"""Hybrid 3-stage enrichment pipeline: ATS/pay rules -> required DecisionEnricher -> optional AI."""

from __future__ import annotations

import asyncio
import logging

from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    JobDetail,
    WorkType,
)
from applygator.core.storage import StorageRepository
from applygator.enricher.ai import AIEnricher
from applygator.enricher.decision import DecisionEnricher, DecisionResult
from applygator.enricher.rules import (
    STAGE1_PREGATE_MODEL_VERSION,
    DeterministicExtraction,
    extract_deterministic_details,
    should_skip_decision_pregate,
)

logger = logging.getLogger(__name__)


def _merge_decision_fields(base: EnrichedFields, decision: DecisionResult) -> EnrichedFields:
    """Merge Stage 2A decision output into Stage 1 ATS/pay fields."""
    workplace_type = base.workplace_type
    if workplace_type in (None, WorkType.UNKNOWN) and decision.workplace_type is not None:
        workplace_type = decision.workplace_type

    return EnrichedFields(
        location=base.location,
        workplace_type=workplace_type,
        is_internship=decision.is_internship,
        internship_probability=decision.internship_probability,
        internship_terms=list(dict.fromkeys(decision.terms)),
        duration_months=sorted(set(decision.duration_months)),
        disciplines=list(decision.disciplines),
        country=decision.country,
        us_citizen_required=decision.us_citizen_required,
        pay_min=base.pay_min,
        pay_max=base.pay_max,
        pay_currency=base.pay_currency,
        pay_period=base.pay_period,
        pay_raw=base.pay_raw,
        decision_model_version=decision.decision_model_version,
    )


class EnrichmentPipeline:
    """Pulls pending/retryable jobs and runs Stage 1 ATS/pay, Stage 2A decision, Stage 2B AI."""

    def __init__(
        self,
        repository: StorageRepository,
        ai_enricher: AIEnricher,
        decision_enricher: DecisionEnricher,
        batch_size: int = 20,
    ) -> None:
        self._repo = repository
        self._ai = ai_enricher
        self._decision = decision_enricher
        self._batch_size = batch_size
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

    async def _persist_job_result(
        self,
        job_id: int,
        job_fields: EnrichedFields,
        status: EnrichmentStatus,
    ) -> None:
        """Persist merged Stage 1/2A/2B fields atomically when supported by repository."""
        if hasattr(self._repo, "apply_full_enrichment"):
            await self._repo.apply_full_enrichment(
                job_id, job_fields, enrichment_status=status
            )
            return

        job_decision = self._last_decisions[job_id]
        job_det = self._last_deterministic[job_id]

        await self._repo.apply_enrichment(job_id, job_fields, status)

        fallback_workplace: str | None = None
        if job_fields.workplace_type not in (None, WorkType.UNKNOWN):
            fallback_workplace = job_fields.workplace_type.value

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

        await self._repo.apply_decision_enrichment(
            job_id,
            is_internship=job_decision.is_internship,
            internship_probability=job_decision.internship_probability,
            internship_terms=list(dict.fromkeys(job_decision.terms)),
            duration_months=sorted(set(job_decision.duration_months)),
            disciplines=list(job_decision.disciplines),
            country=job_decision.country,
            us_citizen_required=job_decision.us_citizen_required,
            decision_model_version=job_decision.decision_model_version,
            workplace_type=fallback_workplace,
            pay_min=fallback_pay_min,
            pay_max=fallback_pay_max,
            pay_currency=fallback_pay_currency,
            pay_period=fallback_pay_period,
            pay_raw=fallback_pay_raw,
            enrichment_status=status,
        )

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
            pregated_count = 0

            for job in batch:
                # Stage 1: Deterministic ATS metadata preservation + pay-range regex
                det = await asyncio.to_thread(
                    extract_deterministic_details,
                    job.title,
                    job.raw_description,
                    job.location,
                    workplace_type=job.workplace_type,
                    pay_min=job.pay_min,
                    pay_max=job.pay_max,
                    pay_currency=job.pay_currency,
                    pay_period=job.pay_period,
                    pay_raw=job.pay_raw,
                )
                self._last_deterministic[job.id] = det
                fields = det.to_enriched_fields()

                # Stage 1 pre-gate: fast-skip obvious senior/permanent roles before Stage 2A
                if should_skip_decision_pregate(
                    job.title,
                    department=job.department,
                    team=job.team,
                    employment_type=job.employment_type,
                ):
                    pregated_count += 1
                    decision = DecisionResult(
                        is_internship=False,
                        internship_probability=0.0,
                        terms=[],
                        duration_months=[],
                        disciplines=[],
                        workplace_type=None,
                        should_escalate_to_generative=False,
                        decision_model_version=STAGE1_PREGATE_MODEL_VERSION,
                    )
                    logger.debug(
                        "Stage 1 pre-gate skipped DecisionEnricher for job_id=%d title=%r",
                        job.id,
                        job.title,
                    )
                else:
                    # Stage 2A: Required Gemini DecisionEnricher (fail-fast, zero silent fallback)
                    try:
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
                    except Exception:
                        # Persist already-evaluated jobs in this batch so paid Stage 2A
                        # quota is never discarded when a later job fails.
                        needs_ai_ids_partial = {j.id for j in needs_ai_jobs}
                        for prev_job_id, prev_fields in partial.items():
                            prev_status = (
                                EnrichmentStatus.FAILED
                                if self._ai.is_enabled and prev_job_id in needs_ai_ids_partial
                                else EnrichmentStatus.DONE
                            )
                            await self._persist_job_result(
                                prev_job_id, prev_fields, prev_status
                            )
                        await self._repo.apply_enrichment(
                            job.id, fields, EnrichmentStatus.FAILED
                        )
                        raise

                self._last_decisions[job.id] = decision
                fields = _merge_decision_fields(fields, decision)
                if decision.should_escalate_to_generative:
                    needs_ai_jobs.append(job)

                partial[job.id] = fields

            if pregated_count:
                logger.info(
                    "Stage 1 pre-gate fast-skipped %d/%d job(s) before DecisionEnricher",
                    pregated_count,
                    len(batch),
                )

            # Stage 2B: Optional generative AI enrichment for escalated jobs
            ai_failed = False
            if needs_ai_jobs and self._ai.is_enabled:
                try:
                    updated = await self._ai.enrich_batch(needs_ai_jobs, partial)
                    partial.update(updated)
                except Exception:
                    logger.exception(
                        "AI enrichment batch failed; persisting decision fields "
                        "and keeping %d escalated job(s) retryable",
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
                await self._persist_job_result(job.id, partial[job.id], status)
                processed += 1

            if ai_failed or len(batch) < self._batch_size:
                break

        return processed
