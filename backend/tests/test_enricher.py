"""Offline unit tests for deterministic rules, batched AI enricher, and enrichment pipeline."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    FetchOutcome,
    PositionType,
    RawJob,
    WorkType,
)
from applygator.enricher.ai import AIEnricher
from applygator.enricher.pipeline import EnrichmentPipeline
from applygator.enricher.rules import extract_deterministic


def test_extract_intern_remote_with_duration() -> None:
    fields = extract_deterministic(
        title="Software Engineer Intern",
        raw_description="Join our remote team for a 12-week summer internship.",
        location="Remote (US)",
    )
    assert fields.role == "Software Engineering"
    assert fields.position_type == PositionType.INTERN
    assert fields.work_type == WorkType.REMOTE
    assert fields.duration == "12-week"


def test_extract_new_grad_hybrid() -> None:
    fields = extract_deterministic(
        title="New Grad Machine Learning Engineer",
        raw_description="This is a hybrid role in San Francisco.",
        location="San Francisco, CA",
    )
    assert fields.role == "ML / AI"
    assert fields.position_type == PositionType.NEW_GRAD
    assert fields.work_type == WorkType.HYBRID


def test_extract_full_time_onsite() -> None:
    fields = extract_deterministic(
        title="Backend Engineer",
        raw_description="Full-time on-site position building distributed systems.",
        location="Seattle, WA",
    )
    assert fields.role == "Backend"
    assert fields.position_type == PositionType.FULL_TIME
    assert fields.work_type == WorkType.ONSITE


def test_extract_strips_html_tags_and_script_noise() -> None:
    fields = extract_deterministic(
        title="<b>Backend</b> Engineer",
        raw_description=(
            '<div class="remote-banner" data-mode="hybrid">'
            "<script>const job = {type: 'intern', work: 'remote'};</script>"
            "<style>.hybrid { display: none; }</style>"
            "<p>Full-time in-office role building APIs.</p>"
            "</div>"
        ),
        location="<span>Seattle, WA</span>",
    )
    assert fields.role == "Backend"
    assert fields.position_type == PositionType.FULL_TIME
    assert fields.work_type == WorkType.ONSITE
    assert fields.location == "Seattle, WA"


def test_extract_decodes_entity_encoded_html() -> None:
    fields = extract_deterministic(
        title="Machine&nbsp;Learning &amp; Data Engineer",
        raw_description=(
            "&lt;p&gt;16-week co&#45;op working &lt;strong&gt;remote&lt;/strong&gt; "
            "with our research team.&lt;/p&gt;"
        ),
        location="Toronto &amp; Remote",
    )
    assert fields.role == "ML / AI"
    assert fields.position_type == PositionType.INTERN
    assert fields.work_type == WorkType.REMOTE
    assert fields.duration == "16-week"
    assert fields.location == "Toronto & Remote"


class _FakeHttpClient:
    """Offline fake implementing HttpClient.post_json for AIEnricher tests."""

    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def post_json(
        self,
        url: str,
        json_body: dict[str, Any] | list[Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        self.calls.append({"url": url, "json_body": json_body, "kwargs": kwargs})
        if self._error is not None:
            raise self._error
        return self._response


async def test_ai_enricher_skips_when_no_api_key(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="no-key-1",
                    canonical_url="https://acme.example.com/jobs/no-key-1",
                    title="Platform Specialist",
                    raw_description="Build internal tools.",
                )
            ]
        ),
        datetime.now(UTC),
    )
    jobs = await repo.get_retryable_enrichment_jobs()
    fake_http = _FakeHttpClient(error=AssertionError("HTTP should not be called"))
    enricher = AIEnricher(api_key=None, http_client=fake_http)  # type: ignore[arg-type]

    partial = {
        jobs[0].id: EnrichedFields(
            position_type=PositionType.UNKNOWN,
            work_type=WorkType.UNKNOWN,
        )
    }
    assert not enricher.is_enabled
    result = await enricher.enrich_batch(jobs, partial)
    assert result == partial
    assert fake_http.calls == []


async def test_ai_enricher_batches_and_preserves_deterministic_fields(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="ai-1",
                    canonical_url="https://acme.example.com/jobs/ai-1",
                    title="Platform Specialist",
                    raw_description="<p>Work with our <b>cloud</b> engineers.</p>",
                    location="Austin, TX",
                ),
                RawJob(
                    external_job_id="ai-2",
                    canonical_url="https://acme.example.com/jobs/ai-2",
                    title="Backend Engineer",
                    raw_description="<p>Distributed systems team.</p>",
                    location="New York, NY",
                ),
            ]
        ),
        datetime.now(UTC),
    )
    jobs = await repo.get_retryable_enrichment_jobs()
    by_ext = {j.external_job_id: j for j in jobs}
    job1 = by_ext["ai-1"]
    job2 = by_ext["ai-2"]

    ai_json = {
        "jobs": [
            {
                "id": job1.id,
                "role": "Infra / SRE",
                "position_type": "full_time",
                "work_type": "hybrid",
                "duration": None,
                "location": "Should Not Overwrite",
            },
            {
                "id": job2.id,
                "role": "Frontend",  # deterministic already set Backend -> must be preserved
                "position_type": "full_time",
                "work_type": "remote",
                "duration": "6 months",
                "location": None,
            },
            {
                "id": 999999,
                "role": "Ignored",
                "position_type": "invalid_enum",
                "work_type": "invalid_enum",
            },
        ]
    }
    fake_http = _FakeHttpClient(
        response={
            "choices": [
                {
                    "message": {
                        "content": f"```json\n{json.dumps(ai_json)}\n```",
                    }
                }
            ]
        }
    )
    enricher = AIEnricher(
        api_key="sk-test-key",
        model="gpt-4o-mini",
        base_url="https://ai.example.test/v1",
        http_client=fake_http,  # type: ignore[arg-type]
    )

    partial = {
        job1.id: extract_deterministic(job1.title, job1.raw_description, job1.location),
        job2.id: extract_deterministic(job2.title, job2.raw_description, job2.location),
    }
    merged = await enricher.enrich_batch([job1, job2], partial)

    assert len(fake_http.calls) == 1
    call = fake_http.calls[0]
    assert call["url"] == "https://ai.example.test/v1/chat/completions"
    assert call["kwargs"]["headers"]["Authorization"] == "Bearer sk-test-key"
    user_payload = json.loads(call["json_body"]["messages"][1]["content"])
    assert len(user_payload["jobs"]) == 2
    # HTML was stripped from description sent to AI
    assert "<p>" not in user_payload["jobs"][0]["description"]
    assert "<b>" not in user_payload["jobs"][0]["description"]

    assert merged[job1.id].role == "Infra / SRE"
    assert merged[job1.id].position_type == PositionType.FULL_TIME
    assert merged[job1.id].work_type == WorkType.HYBRID
    assert merged[job1.id].location == "Austin, TX"

    # Deterministic role "Backend" was preserved over AI suggestion "Frontend"
    assert merged[job2.id].role == "Backend"
    assert merged[job2.id].position_type == PositionType.FULL_TIME
    assert merged[job2.id].work_type == WorkType.REMOTE
    assert merged[job2.id].duration == "6 months"


async def test_ai_enricher_raises_on_malformed_response(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="bad-resp-1",
                    canonical_url="https://acme.example.com/jobs/bad-resp-1",
                    title="Generalist",
                    raw_description="Details inside.",
                )
            ]
        ),
        datetime.now(UTC),
    )
    jobs = await repo.get_retryable_enrichment_jobs()
    fake_http = _FakeHttpClient(response={"choices": []})
    enricher = AIEnricher(api_key="sk-test", http_client=fake_http)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="choices"):
        await enricher.enrich_batch(jobs, {jobs[0].id: EnrichedFields()})


async def test_pipeline_ai_outage_persists_deterministic_and_retries_cleanly(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                # Fully resolved by deterministic rules (does NOT need AI)
                RawJob(
                    external_job_id="det-complete",
                    canonical_url="https://acme.example.com/jobs/det-complete",
                    title="Software Engineer Intern",
                    raw_description="12-week remote summer internship.",
                    location="Remote",
                ),
                # Partially resolved (role=Backend, position_type=FULL_TIME, work_type=UNKNOWN)
                RawJob(
                    external_job_id="needs-ai",
                    canonical_url="https://acme.example.com/jobs/needs-ai",
                    title="Backend Engineer",
                    raw_description="Full-time distributed systems role.",
                    location="Seattle, WA",
                ),
            ]
        ),
        datetime.now(UTC),
    )

    all_jobs = await repo.get_retryable_enrichment_jobs()
    by_ext = {j.external_job_id: j for j in all_jobs}
    det_id = by_ext["det-complete"].id
    ambig_id = by_ext["needs-ai"].id

    # Cycle 1: AI outage
    failing_http = _FakeHttpClient(error=RuntimeError("503 Service Unavailable"))
    failing_ai = AIEnricher(api_key="sk-test", http_client=failing_http)  # type: ignore[arg-type]
    pipeline_outage = EnrichmentPipeline(repository=repo, ai_enricher=failing_ai, batch_size=20)

    processed_1 = await pipeline_outage.run()
    assert processed_1 == 2
    assert len(failing_http.calls) == 1

    # Deterministic-complete job is DONE with all fields persisted
    det_after_outage = await repo.get_job(det_id)
    assert det_after_outage is not None
    assert det_after_outage.enrichment_status == EnrichmentStatus.DONE
    assert det_after_outage.role == "Software Engineering"
    assert det_after_outage.position_type == PositionType.INTERN
    assert det_after_outage.work_type == WorkType.REMOTE
    assert det_after_outage.duration == "12-week"

    # Ambiguous job STILL has its deterministic fields persisted, and is FAILED (retryable)
    ambig_after_outage = await repo.get_job(ambig_id)
    assert ambig_after_outage is not None
    assert ambig_after_outage.enrichment_status == EnrichmentStatus.FAILED
    assert ambig_after_outage.role == "Backend"
    assert ambig_after_outage.position_type == PositionType.FULL_TIME
    assert ambig_after_outage.work_type == WorkType.UNKNOWN

    # Cycle 2: AI recovers and retries only the FAILED job
    recovered_http = _FakeHttpClient(
        response={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "jobs": [
                                    {
                                        "id": ambig_id,
                                        "role": "Backend",
                                        "position_type": "full_time",
                                        "work_type": "hybrid",
                                        "duration": None,
                                        "location": None,
                                    }
                                ]
                            }
                        )
                    }
                }
            ]
        }
    )
    recovered_ai = AIEnricher(api_key="sk-test", http_client=recovered_http)  # type: ignore[arg-type]
    pipeline_recovered = EnrichmentPipeline(
        repository=repo, ai_enricher=recovered_ai, batch_size=20
    )

    processed_2 = await pipeline_recovered.run()
    assert processed_2 == 1
    assert len(recovered_http.calls) == 1

    ambig_after_retry = await repo.get_job(ambig_id)
    assert ambig_after_retry is not None
    assert ambig_after_retry.enrichment_status == EnrichmentStatus.DONE
    assert ambig_after_retry.role == "Backend"
    assert ambig_after_retry.position_type == PositionType.FULL_TIME
    assert ambig_after_retry.work_type == WorkType.HYBRID

    # Cycle 3: nothing left to enrich
    assert await pipeline_recovered.run() == 0
