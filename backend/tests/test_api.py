"""Offline API tests using FastAPI ASGITransport."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from applygator.core.config import CompanyConfig
from applygator.core.schemas import FetchOutcome, JobUserStatus, RawJob
from applygator.fetchers.base import BaseFetcher
from applygator.fetchers.registry import register_fetcher


async def test_health_and_openapi(api_client) -> None:
    client, _ = api_client
    resp = await client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    schema_resp = await client.get("/openapi.json")
    assert schema_resp.status_code == 200
    assert "/api/v1/jobs" in schema_resp.json()["paths"]


async def test_jobs_list_detail_and_patch(api_client) -> None:
    client, repo = api_client
    await repo.sync_fetch_outcome(
        "acme",
        FetchOutcome(
            jobs=[
                RawJob(
                    external_job_id="a1",
                    canonical_url="https://acme.example.com/jobs/a1",
                    title="Backend Engineer",
                    raw_description="Python & SQLite",
                    location="Remote",
                ),
                RawJob(
                    external_job_id="a2",
                    canonical_url="https://acme.example.com/jobs/a2",
                    title="Frontend Engineer",
                    raw_description="React & TypeScript",
                    location="New York",
                ),
            ]
        ),
        datetime.now(UTC),
    )

    list_resp = await client.get("/api/v1/jobs", params={"search": "Backend"})
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total"] == 1
    job_id = body["items"][0]["id"]
    assert "raw_description" not in body["items"][0]

    detail_resp = await client.get(f"/api/v1/jobs/{job_id}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["raw_description"] == "Python & SQLite"

    patch_resp = await client.patch(
        f"/api/v1/jobs/{job_id}",
        json={"status": JobUserStatus.APPLIED.value, "is_saved": True},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["status"] == "applied"
    assert patch_resp.json()["is_saved"] is True


async def test_concurrent_refresh_returns_202_and_409(api_client) -> None:
    client, _ = api_client
    gate = asyncio.Event()

    @register_fetcher("greenhouse")
    class _GatedFetcher(BaseFetcher):
        async def fetch(self, company: CompanyConfig) -> FetchOutcome:
            await gate.wait()
            return FetchOutcome(jobs=[])

    resp1, resp2 = await asyncio.gather(
        client.post("/api/v1/refresh"),
        client.post("/api/v1/refresh"),
    )
    assert {resp1.status_code, resp2.status_code} == {202, 409}

    # Release the gate and wait for the background task to finish and release the guard
    gate.set()
    await asyncio.sleep(0.05)

    resp3 = await client.post("/api/v1/refresh")
    assert resp3.status_code == 202
    await asyncio.sleep(0.05)
