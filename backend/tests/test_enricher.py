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
from applygator.enricher.decision import (
    APPLYGATOR_QUESTIONS,
    DecisionEnricher,
    build_decision_document,
)
from applygator.enricher.pipeline import EnrichmentPipeline
from applygator.enricher.ratelimit import AsyncRateLimiter
from applygator.enricher.rules import extract_deterministic, extract_deterministic_details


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


# ---------------------------------------------------------------------------
# Wave 4 Track 4B: Deterministic rules upgrade, DecisionEnricher, Hybrid Pipeline
# ---------------------------------------------------------------------------


def test_deterministic_terms_durations_and_pay_ranges() -> None:
    det = extract_deterministic_details(
        title="Robotics Software Intern (Winter/Summer 2027)",
        raw_description=(
            "<p>Available for 4 or 8 months (also open to 12-16 months co-op). "
            "Also hiring for Fall 2027. Compensation: CAD $32.50 - $44/hr.</p>"
        ),
        location="Waterloo, ON",
    )
    assert det.is_internship is True
    assert det.position_type == PositionType.INTERN
    assert det.terms == ["Winter 2027", "Summer 2027", "Fall 2027"]
    assert det.duration_months == [4, 8, 12, 16]
    assert det.pay_min == 32.5
    assert det.pay_max == 44.0
    assert det.pay_currency == "CAD"
    assert det.pay_period == "hour"
    assert det.pay_raw is not None and "32.50" in det.pay_raw


def test_deterministic_yearly_pay_k_and_usd() -> None:
    det = extract_deterministic_details(
        title="Firmware Engineer",
        raw_description="Full-time role paying USD $95k–$120k/yr plus equity.",
        location="San Jose, CA",
    )
    assert det.pay_min == 95000.0
    assert det.pay_max == 120000.0
    assert det.pay_currency == "USD"
    assert det.pay_period == "year"


def test_deterministic_preserves_ats_structured_fields() -> None:
    det = extract_deterministic_details(
        title="Engineering Associate",
        # Description has conflicting keywords and pay numbers that must NOT overwrite ATS
        raw_description=(
            "Full-time remote opportunity. Some interns earn $25-$30/hr. "
            "Autumn 2027 cohort available for 8-month term."
        ),
        location="Toronto, ON",
        employment_type="intern",
        workplace_type="onsite",
        pay_min=42.0,
        pay_max=50.0,
        pay_currency="CAD",
        pay_period="hour",
        pay_raw="CAD 42-50/hr (ATS)",
    )
    assert det.position_type == PositionType.INTERN
    assert det.is_internship is True
    assert det.work_type == WorkType.ONSITE
    assert det.pay_min == 42.0
    assert det.pay_max == 50.0
    assert det.pay_currency == "CAD"
    assert det.pay_period == "hour"
    assert det.pay_raw == "CAD 42-50/hr (ATS)"
    assert det.terms == ["Fall 2027"]
    assert det.duration_months == [8]


class _FakeDecisionsAPI:
    def __init__(
        self,
        response: Any = None,
        error: Exception | None = None,
        response_fn: Any = None,
    ) -> None:
        self._response = response
        self._error = error
        self._response_fn = response_fn
        self.calls: list[dict[str, Any]] = []

    async def decide(
        self,
        *,
        model: str,
        contents: str,
        questions: list[dict[str, Any]],
    ) -> Any:
        self.calls.append({"model": model, "contents": contents, "questions": questions})
        if self._error is not None:
            raise self._error
        if self._response_fn is not None:
            return self._response_fn(contents)
        return self._response


class _FakeGenAIClient:
    def __init__(
        self,
        response: Any = None,
        error: Exception | None = None,
        response_fn: Any = None,
    ) -> None:
        self.decisions_api = _FakeDecisionsAPI(
            response=response, error=error, response_fn=response_fn
        )

        class _AioNamespace:
            def __init__(self, decisions: _FakeDecisionsAPI) -> None:
                self.decisions = decisions

        self.aio = _AioNamespace(self.decisions_api)


def _make_decision_response(
    *,
    is_internship: float = 0.90,
    term_winter_2027: float = 0.0,
    term_summer_2027: float = 0.0,
    term_fall_2027: float = 0.0,
    term_rolling: float = 0.0,
    dur_4m: float = 0.0,
    dur_8m: float = 0.0,
    dur_12m: float = 0.0,
    dur_16m: float = 0.0,
    disc_robotics: float = 0.0,
    disc_mechatronics: float = 0.0,
    disc_mechanical: float = 0.0,
    disc_electrical: float = 0.0,
    disc_firmware: float = 0.0,
    disc_software: float = 0.0,
    workplace_choice: str = "unknown",
    workplace_conf: float = 0.90,
    mentions_pay: float = 0.0,
    mentions_specific_dates: float = 0.0,
) -> dict[str, Any]:
    return {
        "answers": [
            {"id": "is_internship", "probability": is_internship},
            {"id": "term_winter_2027", "probability": term_winter_2027},
            {"id": "term_summer_2027", "probability": term_summer_2027},
            {"id": "term_fall_2027", "probability": term_fall_2027},
            {"id": "term_rolling", "probability": term_rolling},
            {"id": "dur_4m", "probability": dur_4m},
            {"id": "dur_8m", "probability": dur_8m},
            {"id": "dur_12m", "probability": dur_12m},
            {"id": "dur_16m", "probability": dur_16m},
            {"id": "disc_robotics", "probability": disc_robotics},
            {"id": "disc_mechatronics", "probability": disc_mechatronics},
            {"id": "disc_mechanical", "probability": disc_mechanical},
            {"id": "disc_electrical", "probability": disc_electrical},
            {"id": "disc_firmware", "probability": disc_firmware},
            {"id": "disc_software", "probability": disc_software},
            {
                "id": "workplace_type",
                "choice": workplace_choice,
                "confidence": workplace_conf,
            },
            {"id": "mentions_pay", "probability": mentions_pay},
            {"id": "mentions_specific_dates", "probability": mentions_specific_dates},
        ]
    }


def test_decision_questions_and_document_builder() -> None:
    keys = [q.key for q in APPLYGATOR_QUESTIONS]
    assert len(keys) == 18
    assert "is_internship" in keys
    assert "term_rolling" in keys
    assert "workplace_type" in keys
    assert "mentions_pay" in keys
    assert "mentions_specific_dates" in keys

    long_desc = "<p>" + ("A" * 500) + "</p>"
    doc = build_decision_document(
        title="Firmware Intern",
        raw_description=long_desc,
        company="Acme Robotics",
        location="Toronto, ON",
        employment_type="intern",
        department="Embedded Systems",
        max_description_chars=100,
    )
    assert "Title: Firmware Intern" in doc
    assert "Company: Acme Robotics" in doc
    assert "Location: Toronto, ON" in doc
    assert "Employment Type (ATS): intern" in doc
    assert "Department: Embedded Systems" in doc
    assert "<p>" not in doc
    assert doc.endswith("...")


async def test_decision_enricher_internship_threshold_and_ats_override() -> None:
    # 0.25 passes default threshold
    client_pass = _FakeGenAIClient(response=_make_decision_response(is_internship=0.25))
    enricher_pass = DecisionEnricher(client=client_pass)
    res_pass = await enricher_pass.evaluate(title="Student Engineer", raw_description="Details")
    assert res_pass is not None
    assert res_pass.is_internship is True
    assert res_pass.internship_probability == 0.25
    assert res_pass.decision_model_version == "gemini-decision-1"

    # 0.24 fails default threshold
    client_fail = _FakeGenAIClient(response=_make_decision_response(is_internship=0.24))
    enricher_fail = DecisionEnricher(client=client_fail)
    res_fail = await enricher_fail.evaluate(title="Staff Engineer", raw_description="Details")
    assert res_fail is not None
    assert res_fail.is_internship is False
    assert res_fail.internship_probability == 0.24

    # ATS employment_type == "intern" forces True even when probability is 0.05
    client_ats = _FakeGenAIClient(response=_make_decision_response(is_internship=0.05))
    enricher_ats = DecisionEnricher(client=client_ats)
    res_ats = await enricher_ats.evaluate(
        title="Hardware Builder",
        raw_description="Details",
        employment_type="intern",
    )
    assert res_ats is not None
    assert res_ats.is_internship is True
    assert res_ats.internship_probability == 0.05


async def test_decision_enricher_multilabel_and_workplace_rules() -> None:
    client = _FakeGenAIClient(
        response=_make_decision_response(
            is_internship=0.88,
            term_winter_2027=0.50,
            term_summer_2027=0.49,
            term_fall_2027=0.72,
            dur_4m=0.55,
            dur_8m=0.49,
            dur_12m=0.80,
            dur_16m=0.10,
            disc_robotics=0.45,
            disc_mechatronics=0.44,
            disc_firmware=0.91,
            disc_software=0.62,
            workplace_choice="hybrid",
            workplace_conf=0.75,
            mentions_pay=0.40,
            mentions_specific_dates=0.20,
        )
    )
    enricher = DecisionEnricher(client=client)

    res = await enricher.evaluate(
        title="Robotics Firmware Co-op",
        raw_description="Join our autonomy team.",
        pay_min=None,
    )
    assert res is not None
    assert res.terms == ["Winter 2027", "Fall 2027"]
    assert res.duration_months == [4, 12]
    assert res.disciplines == ["robotics", "firmware", "software"]
    assert res.workplace_type == WorkType.HYBRID
    assert res.should_escalate_to_generative is True

    # When ATS workplace_type is present, DecisionEnricher must NOT override it
    res_with_ats_wp = await enricher.evaluate(
        title="Robotics Firmware Co-op",
        raw_description="Join our autonomy team.",
        workplace_type="onsite",
        pay_min=40.0,
    )
    assert res_with_ats_wp is not None
    assert res_with_ats_wp.workplace_type is None
    assert res_with_ats_wp.should_escalate_to_generative is False

    # workplace_type == "unknown" or confidence < 0.70 yields None
    client_unknown = _FakeGenAIClient(
        response=_make_decision_response(workplace_choice="unknown", workplace_conf=0.99)
    )
    res_unk = await DecisionEnricher(client=client_unknown).evaluate(
        title="Intern", raw_description="Details"
    )
    assert res_unk is not None
    assert res_unk.workplace_type is None

    client_low_conf = _FakeGenAIClient(
        response=_make_decision_response(workplace_choice="remote", workplace_conf=0.69)
    )
    res_low = await DecisionEnricher(client=client_low_conf).evaluate(
        title="Intern", raw_description="Details"
    )
    assert res_low is not None
    assert res_low.workplace_type is None


async def test_decision_enricher_disabled_and_error_degradation() -> None:
    disabled = DecisionEnricher(api_key=None)
    assert not disabled.is_enabled
    assert await disabled.evaluate(title="Intern", raw_description="Details") is None

    failing_client = _FakeGenAIClient(error=RuntimeError("429 Too Many Requests"))
    failing_enricher = DecisionEnricher(client=failing_client)
    assert await failing_enricher.evaluate(title="Intern", raw_description="Details") is None

    malformed_client = _FakeGenAIClient(response={"unexpected": "payload"})
    malformed_enricher = DecisionEnricher(client=malformed_client)
    assert await malformed_enricher.evaluate(title="Intern", raw_description="Details") is None


async def test_hybrid_pipeline_stage2b_routing(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                # 1. Internship, mentions_pay >= 0.40, pay_min=None -> MUST escalate to Stage 2B
                RawJob(
                    external_job_id="esc-pay",
                    canonical_url="https://acme.example.com/jobs/esc-pay",
                    title="Autonomy Intern",
                    raw_description="Competitive hourly wage discussed during interviews.",
                    location="Toronto, ON",
                ),
                # 2. Non-internship -> MUST SKIP Stage 2B even with missing role/work_type
                RawJob(
                    external_job_id="skip-non-intern",
                    canonical_url="https://acme.example.com/jobs/skip-non-intern",
                    title="Account Executive",
                    raw_description="Enterprise sales team.",
                    location="New York, NY",
                ),
                # 3. Internship with pay already extracted in Stage 1, dates < 0.60 -> SKIP Stage 2B
                RawJob(
                    external_job_id="skip-has-pay",
                    canonical_url="https://acme.example.com/jobs/skip-has-pay",
                    title="Firmware Co-op",
                    raw_description="Compensation is $38-$44/hr. 4-month term.",
                    location="Waterloo, ON",
                ),
                # 4. Internship with pay already extracted, BUT dates >= 0.60 -> MUST escalate
                RawJob(
                    external_job_id="esc-dates",
                    canonical_url="https://acme.example.com/jobs/esc-dates",
                    title="Mechatronics Intern",
                    raw_description="Pays $35/hr. Starts May 4, 2027; apply by Jan 15, 2027.",
                    location="Vancouver, BC",
                ),
            ]
        ),
        datetime.now(UTC),
    )

    jobs = await repo.get_retryable_enrichment_jobs()
    by_ext = {j.external_job_id: j for j in jobs}

    def _decision_router(contents: str) -> dict[str, Any]:
        if "Autonomy Intern" in contents:
            return _make_decision_response(
                is_internship=0.95,
                disc_robotics=0.85,
                workplace_choice="hybrid",
                workplace_conf=0.88,
                mentions_pay=0.65,
                mentions_specific_dates=0.10,
            )
        if "Account Executive" in contents:
            return _make_decision_response(
                is_internship=0.04,
                mentions_pay=0.90,
                mentions_specific_dates=0.90,
            )
        if "Firmware Co-op" in contents:
            return _make_decision_response(
                is_internship=0.92,
                disc_firmware=0.90,
                workplace_choice="onsite",
                workplace_conf=0.91,
                mentions_pay=0.95,
                mentions_specific_dates=0.25,
            )
        return _make_decision_response(
            is_internship=0.91,
            disc_mechatronics=0.88,
            mentions_pay=0.80,
            mentions_specific_dates=0.82,
        )

    decision_client = _FakeGenAIClient(response_fn=_decision_router)
    decision_enricher = DecisionEnricher(client=decision_client)

    ai_json = {
        "jobs": [
            {
                "id": by_ext["esc-pay"].id,
                "role": "Robotics",
                "position_type": "intern",
                "work_type": "hybrid",
                "duration": "4 months",
                "location": None,
            },
            {
                "id": by_ext["esc-dates"].id,
                "role": "Mechatronics",
                "position_type": "intern",
                "work_type": "onsite",
                "duration": "4 months",
                "location": None,
            },
        ]
    }
    fake_http = _FakeHttpClient(
        response={"choices": [{"message": {"content": json.dumps(ai_json)}}]}
    )
    ai_enricher = AIEnricher(api_key="sk-test", http_client=fake_http)  # type: ignore[arg-type]

    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=ai_enricher,
        batch_size=20,
        decision_enricher=decision_enricher,
    )
    processed = await pipeline.run()
    assert processed == 4

    # Stage 2A ran for all 4 jobs
    assert len(decision_client.decisions_api.calls) == 4

    # Stage 2B ran ONLY for the 2 escalated jobs (esc-pay and esc-dates)
    assert len(fake_http.calls) == 1
    sent_payload = json.loads(fake_http.calls[0]["json_body"]["messages"][1]["content"])
    sent_ids = {item["id"] for item in sent_payload["jobs"]}
    assert sent_ids == {by_ext["esc-pay"].id, by_ext["esc-dates"].id}

    # Verify Stage 2A merged fields persisted even for non-escalated internship
    fw_job = await repo.get_job(by_ext["skip-has-pay"].id)
    assert fw_job is not None
    assert fw_job.enrichment_status == EnrichmentStatus.DONE
    assert fw_job.role == "Firmware"
    assert fw_job.work_type == WorkType.ONSITE
    assert fw_job.position_type == PositionType.INTERN


async def test_hybrid_pipeline_graceful_fallback_on_decision_error(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="fallback-1",
                    canonical_url="https://acme.example.com/jobs/fallback-1",
                    title="Platform Specialist",
                    raw_description="Build cloud tooling.",
                    location="Austin, TX",
                )
            ]
        ),
        datetime.now(UTC),
    )
    jobs = await repo.get_retryable_enrichment_jobs()
    job_id = jobs[0].id

    # DecisionEnricher raises an API error -> pipeline degrades to Stage 2B fallback
    failing_decision = DecisionEnricher(
        client=_FakeGenAIClient(error=RuntimeError("503 Decision API unavailable"))
    )
    fake_http = _FakeHttpClient(
        response={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "jobs": [
                                    {
                                        "id": job_id,
                                        "role": "Infra / SRE",
                                        "position_type": "full_time",
                                        "work_type": "remote",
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
    ai_enricher = AIEnricher(api_key="sk-test", http_client=fake_http)  # type: ignore[arg-type]
    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=ai_enricher,
        batch_size=20,
        decision_enricher=failing_decision,
    )

    processed = await pipeline.run()
    assert processed == 1
    assert len(fake_http.calls) == 1

    updated = await repo.get_job(job_id)
    assert updated is not None
    assert updated.enrichment_status == EnrichmentStatus.DONE
    assert updated.role == "Infra / SRE"
    assert updated.work_type == WorkType.REMOTE


async def test_hybrid_pipeline_persists_decision_and_reads_parsed_lists(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="dec-persist-1",
                    canonical_url="https://acme.example.com/jobs/dec-persist-1",
                    title="Autonomy Firmware Co-op",
                    raw_description=(
                        "Join our Winter 2027 4-month or 8-month robotics firmware placement. "
                        "Compensation is $42-$48/hr CAD."
                    ),
                    location="Waterloo, ON",
                    department="Autonomy",
                    employment_type="intern",
                    workplace_type="onsite",
                )
            ]
        ),
        datetime.now(UTC),
    )
    jobs = await repo.get_retryable_enrichment_jobs()
    assert len(jobs) == 1
    job_id = jobs[0].id

    decision_client = _FakeGenAIClient(
        response=_make_decision_response(
            is_internship=0.92,
            term_winter_2027=0.88,
            term_fall_2027=0.61,
            dur_4m=0.80,
            dur_8m=0.75,
            disc_robotics=0.85,
            disc_firmware=0.91,
            workplace_choice="remote",
            workplace_conf=0.95,
            mentions_pay=0.70,
            mentions_specific_dates=0.10,
        )
    )
    decision_enricher = DecisionEnricher(client=decision_client)
    ai_enricher = AIEnricher(api_key=None)
    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=ai_enricher,
        batch_size=20,
        decision_enricher=decision_enricher,
    )

    processed = await pipeline.run()
    assert processed == 1

    # Verify JobDetail exposes parsed Python lists and preserves ATS workplace_type
    detail = await repo.get_job(job_id)
    assert detail is not None
    assert detail.enrichment_status == EnrichmentStatus.DONE
    assert detail.is_internship is True
    assert detail.internship_probability == pytest.approx(0.92)
    assert detail.internship_terms == ["Winter 2027", "Fall 2027"]
    assert detail.duration_months == [4, 8]
    assert detail.disciplines == ["robotics", "firmware"]
    assert detail.decision_model_version == "gemini-decision-1"
    # ATS workplace_type="onsite" must NOT be clobbered by decision="remote"
    assert detail.workplace_type == "onsite"
    # Regex fallback pay extracted when ATS pay_min was absent
    assert detail.pay_min == pytest.approx(42.0)
    assert detail.pay_max == pytest.approx(48.0)
    assert detail.pay_currency == "CAD"
    assert detail.pay_period == "hour"

    # Verify JobSummary from list_jobs() also returns parsed Python lists
    listed = await repo.list_jobs(
        is_internship=True,
        terms=["Winter 2027"],
        disciplines=["firmware"],
    )
    assert listed.total == 1
    summary = listed.items[0]
    assert summary.id == job_id
    assert summary.internship_terms == ["Winter 2027", "Fall 2027"]
    assert summary.duration_months == [4, 8]
    assert summary.disciplines == ["robotics", "firmware"]
    assert summary.workplace_type == "onsite"
    assert summary.pay_min == pytest.approx(42.0)


async def test_decision_enricher_google_genai_create_api() -> None:
    """Verify DecisionEnricher calls `aio.decisions.create()` and parses `NoulAnswer.noul`."""

    class _NoulAns:
        def __init__(self, noul: float) -> None:
            self.noul = noul
            self.confidence = max(noul, 1.0 - noul)
            self.type = "noul"

    class _ChoiceAns:
        def __init__(self, choice: str, confidence: float) -> None:
            self.choice = choice
            self.confidence = confidence
            self.type = "choice"

    class _Resp:
        def __init__(self, answers: dict[str, Any]) -> None:
            self.answers = answers

    recorded_calls: list[dict[str, Any]] = []

    class _CreateDecisionsAPI:
        async def create(
            self,
            *,
            model: str,
            input: str,
            questions: dict[str, dict[str, Any]],
        ) -> Any:
            recorded_calls.append({"model": model, "input": input, "questions": questions})
            return _Resp(
                {
                    "is_internship": _NoulAns(0.94),
                    "term_winter_2027": _NoulAns(0.88),
                    "dur_4m": _NoulAns(0.81),
                    "disc_robotics": _NoulAns(0.77),
                    "workplace_type": _ChoiceAns("hybrid", 0.85),
                    "mentions_pay": _NoulAns(0.10),
                    "mentions_specific_dates": _NoulAns(0.20),
                }
            )

    class _CreateGenAIClient:
        def __init__(self) -> None:
            class _Aio:
                decisions = _CreateDecisionsAPI()

            self.aio = _Aio()

    enricher = DecisionEnricher(client=_CreateGenAIClient())
    res = await enricher.evaluate(
        title="Robotics Engineering Student - Winter 2027",
        raw_description="4-month hybrid robotics co-op.",
    )

    assert res is not None
    assert len(recorded_calls) == 1
    call = recorded_calls[0]
    assert call["model"] == "gemini-decision-1"
    assert "Robotics Engineering Student - Winter 2027" in call["input"]
    assert isinstance(call["questions"], dict)
    assert len(call["questions"]) == 18
    assert call["questions"]["is_internship"]["type"] == "noul"
    assert "instructions" in call["questions"]["is_internship"]
    assert call["questions"]["workplace_type"]["type"] == "choice"
    assert set(call["questions"]["workplace_type"]["criteria"].keys()) == {
        "onsite",
        "hybrid",
        "remote",
        "unknown",
    }

    assert res.is_internship is True
    assert res.internship_probability == pytest.approx(0.94)
    assert res.terms == ["Winter 2027"]
    assert res.duration_months == [4]
    assert res.disciplines == ["robotics"]
    assert res.workplace_type == WorkType.HYBRID
    assert res.should_escalate_to_generative is False


async def test_async_rate_limiter_spaces_requests_and_skips_when_disabled() -> None:
    sleeps: list[float] = []
    now = [100.0]

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    # Disabled limiter never sleeps
    unlimited = AsyncRateLimiter(0.0, clock=lambda: now[0], sleep=fake_sleep)
    assert await unlimited.acquire() == 0.0
    assert await unlimited.acquire() == 0.0
    assert sleeps == []

    # 15 RPM -> 4.0s minimum interval
    limiter = AsyncRateLimiter(15.0, clock=lambda: now[0], sleep=fake_sleep)
    assert limiter.min_interval_seconds == pytest.approx(4.0)

    # First call is immediate
    assert await limiter.acquire() == pytest.approx(0.0)
    # Simulate 1.5s elapsed during first request -> second call waits 2.5s
    now[0] += 1.5
    assert await limiter.acquire() == pytest.approx(2.5)
    # Immediate third call waits full 4.0s
    assert await limiter.acquire() == pytest.approx(4.0)
    assert sleeps == [pytest.approx(2.5), pytest.approx(4.0)]


async def test_enrichers_invoke_rpm_rate_limiter(repo_and_engine) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="rpm-1",
                    canonical_url="https://acme.example.com/jobs/rpm-1",
                    title="Platform Specialist",
                    raw_description="Build internal tools.",
                )
            ]
        ),
        datetime.now(UTC),
    )
    jobs = await repo.get_retryable_enrichment_jobs()

    # Stage 2A DecisionEnricher paces each evaluate() call
    decision_sleeps: list[float] = []
    decision_now = [0.0]

    async def fake_decision_sleep(seconds: float) -> None:
        decision_sleeps.append(seconds)
        decision_now[0] += seconds

    decision_limiter = AsyncRateLimiter(
        30.0, clock=lambda: decision_now[0], sleep=fake_decision_sleep
    )
    decision_client = _FakeGenAIClient(response=_make_decision_response(is_internship=0.8))
    decision_enricher = DecisionEnricher(client=decision_client, rate_limiter=decision_limiter)
    await decision_enricher.evaluate(title="Intern 1", raw_description="Details")
    await decision_enricher.evaluate(title="Intern 2", raw_description="Details")
    assert decision_sleeps == [pytest.approx(2.0)]

    # Stage 2B AIEnricher paces each enrich_batch() call
    ai_sleeps: list[float] = []
    ai_now = [0.0]

    async def fake_ai_sleep(seconds: float) -> None:
        ai_sleeps.append(seconds)
        ai_now[0] += seconds

    ai_limiter = AsyncRateLimiter(20.0, clock=lambda: ai_now[0], sleep=fake_ai_sleep)
    fake_http = _FakeHttpClient(
        response={"choices": [{"message": {"content": json.dumps({"jobs": []})}}]}
    )
    ai_enricher = AIEnricher(
        api_key="sk-test",
        http_client=fake_http,  # type: ignore[arg-type]
        rate_limiter=ai_limiter,
    )
    partial = {jobs[0].id: EnrichedFields()}
    await ai_enricher.enrich_batch(jobs, partial)
    await ai_enricher.enrich_batch(jobs, partial)
    assert ai_sleeps == [pytest.approx(3.0)]


async def test_decision_enricher_rolling_and_seasonal_4m_inference() -> None:
    # 1. Fixed seasonal internship with no explicit duration -> infers [4]
    seasonal_client = _FakeGenAIClient(
        response=_make_decision_response(
            is_internship=0.92,
            term_summer_2027=0.88,
            dur_4m=0.25,
        )
    )
    res_seasonal = await DecisionEnricher(client=seasonal_client).evaluate(
        title="Summer 2027 Software Intern",
        raw_description="Join our robotics team in Summer 2027.",
    )
    assert res_seasonal is not None
    assert res_seasonal.terms == ["Summer 2027"]
    assert res_seasonal.duration_months == [4]

    # 2. Fixed seasonal 12-month co-op -> keeps [12], does NOT add 4
    coop_client = _FakeGenAIClient(
        response=_make_decision_response(
            is_internship=0.95,
            term_summer_2027=0.85,
            dur_4m=0.10,
            dur_12m=0.91,
        )
    )
    res_coop = await DecisionEnricher(client=coop_client).evaluate(
        title="12-Month Co-op starting Summer 2027",
        raw_description="Requires a 12-month commitment.",
    )
    assert res_coop is not None
    assert res_coop.terms == ["Summer 2027"]
    assert res_coop.duration_months == [12]

    # 3. Rolling-only internship -> tags Rolling, does NOT auto-infer 4m
    rolling_client = _FakeGenAIClient(
        response=_make_decision_response(
            is_internship=0.89,
            term_rolling=0.86,
            dur_4m=0.20,
        )
    )
    res_rolling = await DecisionEnricher(client=rolling_client).evaluate(
        title="Software Engineering Intern (Year-Round)",
        raw_description="Applications accepted on a rolling basis.",
    )
    assert res_rolling is not None
    assert res_rolling.terms == ["Rolling"]
    assert res_rolling.duration_months == []


async def test_pipeline_decision_enricher_authoritative_over_stage1_regex(
    repo_and_engine,
) -> None:
    repo, _ = repo_and_engine
    await repo.sync_fetch_outcome(
        company_id="acme",
        outcome=FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="noisy-ft-1",
                    title="Senior Robotics Engineer",
                    canonical_url="https://acme.example.com/jobs/noisy-ft-1",
                    raw_description=(
                        "Requires 12 months of C++ experience. "
                        "Shipping our Summer 2027 flagship robot."
                    ),
                )
            ]
        ),
        started_at=datetime(2026, 12, 5, 0, 0, tzinfo=UTC),
    )

    # DecisionEnricher says NOT an internship, no terms, no durations
    decision_client = _FakeGenAIClient(
        response=_make_decision_response(is_internship=0.04)
    )
    pipeline = EnrichmentPipeline(
        repository=repo,
        ai_enricher=AIEnricher(api_key=None),
        decision_enricher=DecisionEnricher(client=decision_client),
    )
    processed = await pipeline.run()
    assert processed == 1

    page = await repo.list_jobs()
    assert len(page.items) == 1
    job = page.items[0]
    assert job.is_internship is False
    assert job.internship_terms == []
    assert job.duration_months == []





