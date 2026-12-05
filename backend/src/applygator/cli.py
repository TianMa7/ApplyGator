"""ApplyGator Typer CLI entrypoint."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

import typer
import uvicorn

from applygator.core.config import AppSettings, load_companies_config
from applygator.core.http import HttpClient
from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    JobDetail,
    JobFilterParams,
)
from applygator.core.storage import (
    StorageRepository,
    create_engine_and_sessionmaker,
    init_db,
)
from applygator.devtools.dry_run import execute_dry_run, format_dry_run_report
from applygator.devtools.inspector import (
    derive_company_id,
    format_inspect_report,
    inspect_careers_url,
    save_snapshot,
)
from applygator.enricher import AIEnricher, DecisionEnricher, EnrichmentPipeline

_WORKDAY_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2})?$")
_WORKDAY_RESERVED_SEGMENTS = frozenset(
    {"wday", "cxs", "job", "details", "login", "assets", "static"}
)
_WORKDAY_PROBE_PAYLOAD: dict[str, Any] = {
    "appliedFacets": {},
    "limit": 1,
    "offset": 0,
    "searchText": "",
}
_WORKDAY_PROBE_HEADERS: dict[str, str] = {
    "Content-Type": "application/json",
    "Accept": "application/json",
}


def parse_workday_url(careers_url: str) -> dict[str, str] | None:
    """Parse ``*.myworkdayjobs.com`` URLs into ``host``, ``tenant``, and ``site``.

    Handles optional locale segments (e.g. ``/en-US/``), trailing slashes, and
    direct ``/wday/cxs/{tenant}/{site}/...`` endpoints.
    """
    parsed = urlparse(careers_url.strip())
    host = (parsed.hostname or "").lower().strip()
    if not host.endswith(".myworkdayjobs.com"):
        return None

    labels = [label for label in host.split(".") if label]
    if len(labels) < 3 or not labels[0]:
        return None

    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return None

    # Direct CXS API URL: /wday/cxs/{tenant}/{site}/...
    if (
        len(segments) >= 4
        and segments[0].lower() == "wday"
        and segments[1].lower() == "cxs"
    ):
        return {"host": host, "tenant": segments[2], "site": segments[3]}

    tenant = labels[0]
    if len(segments) >= 2 and _WORKDAY_LOCALE_RE.match(segments[0]):
        segments = segments[1:]

    site: str | None = None
    for seg in segments:
        if seg.lower() not in _WORKDAY_RESERVED_SEGMENTS and not _WORKDAY_LOCALE_RE.match(seg):
            site = seg
            break

    if not site:
        return None

    return {"host": host, "tenant": tenant, "site": site}


async def probe_workday_board(
    host: str,
    tenant: str,
    site: str,
    *,
    http_client: HttpClient | None = None,
) -> dict[str, Any]:
    """Probe the Workday CXS jobs endpoint with ``limit=1``."""
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"

    async def _run(client: HttpClient) -> dict[str, Any]:
        payload = await client.post_json(
            api_url,
            json_body=dict(_WORKDAY_PROBE_PAYLOAD),
            headers=dict(_WORKDAY_PROBE_HEADERS),
        )
        if not isinstance(payload, dict):
            raise ValueError(f"Unexpected Workday probe response type: {type(payload).__name__}")
        return payload

    if http_client is not None:
        return await _run(http_client)
    async with HttpClient() as managed_client:
        return await _run(managed_client)


def format_workday_inspect_report(
    *,
    careers_url: str,
    company_id: str,
    host: str,
    tenant: str,
    site: str,
    total_jobs: int | None,
    snapshot_path: Path | None = None,
) -> str:
    """Format CLI output for a detected Workday board with a ready-to-paste YAML snippet."""
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    display_name = " ".join(part.capitalize() for part in company_id.split("_") if part) or tenant
    total_str = str(total_jobs) if total_jobs is not None else "unknown"

    lines = [
        f"Company ID: {company_id}",
        "Detected ATS: workday",
        f"Probed API: {api_url}",
        f"Total jobs reported: {total_str}",
    ]
    if snapshot_path is not None:
        lines.append(f"Saved snapshot: {snapshot_path} (json)")
    lines.extend(
        [
            "",
            "Suggested config/companies.yaml snippet:",
            f"  - id: {company_id}",
            f"    name: {display_name}",
            f"    careers_url: {careers_url}",
            "    fetcher_type: workday",
            "    config:",
            f"      host: {host}",
            f"      tenant: {tenant}",
            f"      site: {site}",
            "      fetch_details: true",
            "      max_jobs: 200",
            "    enabled: true",
            "    poll_interval_hours: 6",
        ]
    )
    return "\n".join(lines)


async def _inspect_workday_url(
    careers_url: str,
    workday_parts: dict[str, str],
    *,
    company_id: str | None = None,
    fixtures_root: Path = Path("backend/tests/fixtures"),
    http_client: HttpClient | None = None,
) -> str:
    slug = company_id or derive_company_id(careers_url)
    host = workday_parts["host"]
    tenant = workday_parts["tenant"]
    site = workday_parts["site"]
    payload = await probe_workday_board(host, tenant, site, http_client=http_client)
    snapshot_path = save_snapshot(slug, payload, ext="json", fixtures_root=fixtures_root)
    total_jobs: int | None = None
    if isinstance(payload.get("total"), int):
        total_jobs = int(payload["total"])
    elif isinstance(payload.get("jobPostings"), list):
        total_jobs = len(payload["jobPostings"])
    return format_workday_inspect_report(
        careers_url=careers_url,
        company_id=slug,
        host=host,
        tenant=tenant,
        site=site,
        total_jobs=total_jobs,
        snapshot_path=snapshot_path,
    )

app = typer.Typer(name="applygator", help="ApplyGator job aggregator CLI.")
dev_app = typer.Typer(name="dev", help="Developer inspection and offline schema tools.")
app.add_typer(dev_app, name="dev")


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind host.")] = "0.0.0.0",
    port: Annotated[int, typer.Option(help="Bind port.")] = 8000,
) -> None:
    """Start the FastAPI server with a single Uvicorn worker."""
    uvicorn.run("applygator.api.app:create_app", factory=True, host=host, port=port, workers=1)


@dev_app.command("inspect")
def dev_inspect(
    careers_url: Annotated[str, typer.Argument(help="Company careers page URL.")],
    company_id: Annotated[
        str | None, typer.Option(help="Company slug for fixture directory.")
    ] = None,
) -> None:
    """Fetch a careers URL, detect known ATS, and save a snapshot fixture."""
    workday_parts = parse_workday_url(careers_url)
    if workday_parts is not None:
        try:
            report = asyncio.run(
                _inspect_workday_url(
                    careers_url,
                    workday_parts,
                    company_id=company_id,
                )
            )
            typer.echo(report)
            return
        except Exception:
            pass

    result = asyncio.run(inspect_careers_url(careers_url, company_id=company_id))
    typer.echo(format_inspect_report(result))


@dev_app.command("dry-run")
def dev_dry_run(
    company_id: Annotated[str, typer.Argument(help="Company ID from config/companies.yaml.")],
) -> None:
    """Run a company's fetcher live without writing to SQLite."""
    settings = AppSettings()
    companies = load_companies_config(Path(settings.companies_config_path))
    match = next((c for c in companies if c.id == company_id), None)
    if match is None:
        typer.echo(
            f"Company {company_id!r} not found in {settings.companies_config_path}",
            err=True,
        )
        raise typer.Exit(code=1)

    report = asyncio.run(execute_dry_run(match))
    typer.echo(format_dry_run_report(report))
    if not report.is_valid:
        raise typer.Exit(code=1)


@dataclass(frozen=True)
class ReEnrichSummary:
    """Summary counts produced by `applygator dev re-enrich`."""

    processed: int
    enriched: int
    escalated_to_generative: int
    errors: int


class _ScopedReEnrichRepository:
    """Adapter serving a pre-selected queue of JobDetail records to EnrichmentPipeline."""

    def __init__(self, repo: StorageRepository, targets: list[JobDetail]) -> None:
        self._repo = repo
        self._queue: list[JobDetail] = list(targets)
        self.enriched_ids: set[int] = set()
        self.error_ids: set[int] = set()

    async def get_retryable_enrichment_jobs(self, limit: int = 50) -> list[JobDetail]:
        batch = self._queue[:limit]
        del self._queue[:limit]
        return batch

    async def apply_enrichment(
        self, job_id: int, fields: EnrichedFields, status: EnrichmentStatus
    ) -> None:
        await self._repo.apply_enrichment(job_id, fields, status)
        if status == EnrichmentStatus.FAILED:
            self.error_ids.add(job_id)
        else:
            self.enriched_ids.add(job_id)

    async def apply_decision_enrichment(
        self,
        job_id: int,
        **kwargs: Any,
    ) -> None:
        await self._repo.apply_decision_enrichment(job_id, **kwargs)


async def execute_re_enrich(
    *,
    settings: AppSettings | None = None,
    company_id: str | None = None,
    limit: int | None = None,
    only_missing_decision: bool = True,
    force: bool = False,
    decision_enricher: DecisionEnricher | None = None,
    ai_enricher: AIEnricher | None = None,
) -> ReEnrichSummary:
    """Backfill enrichment on existing SQLite jobs without re-fetching or duplicating rows."""
    app_settings = settings or AppSettings()
    engine, sessionmaker = create_engine_and_sessionmaker(app_settings.database_url)
    try:
        await init_db(engine)
        repo = StorageRepository(sessionmaker)

        target_ids: list[int] = []
        offset = 0
        page_size = 200
        while True:
            page = await repo.list_jobs(
                JobFilterParams(company_id=company_id, limit=page_size, offset=offset),
                is_active=None,
            )
            if not page.items:
                break
            for item in page.items:
                if force:
                    include = True
                elif only_missing_decision:
                    include = item.decision_model_version is None
                else:
                    include = (
                        item.enrichment_status != EnrichmentStatus.DONE
                        or item.decision_model_version is None
                    )
                if include:
                    target_ids.append(item.id)
                    if limit is not None and len(target_ids) >= limit:
                        break
            if (limit is not None and len(target_ids) >= limit) or len(page.items) < page_size:
                break
            offset += page_size

        targets: list[JobDetail] = []
        for jid in target_ids:
            detail = await repo.get_job(jid)
            if detail is not None:
                targets.append(detail)

        if not targets:
            return ReEnrichSummary(
                processed=0,
                enriched=0,
                escalated_to_generative=0,
                errors=0,
            )

        effective_ai = ai_enricher or AIEnricher(
            api_key=app_settings.ai_api_key,
            model=app_settings.ai_model,
            base_url=app_settings.ai_base_url,
            rpm=app_settings.ai_rpm,
        )
        effective_decision = decision_enricher or DecisionEnricher(
            api_key=app_settings.gemini_api_key,
            model=app_settings.decision_model,
            internship_threshold=app_settings.internship_probability_threshold,
            rpm=app_settings.decision_rpm,
        )
        scoped_repo = _ScopedReEnrichRepository(repo, targets)
        pipeline = EnrichmentPipeline(
            repository=scoped_repo,  # type: ignore[arg-type]
            ai_enricher=effective_ai,
            batch_size=app_settings.ai_batch_size,
            decision_enricher=effective_decision,
        )
        processed = await pipeline.run()
        escalated = sum(
            1
            for dec in pipeline.last_decisions.values()
            if dec.should_escalate_to_generative
        )
        return ReEnrichSummary(
            processed=processed,
            enriched=len(scoped_repo.enriched_ids),
            escalated_to_generative=escalated,
            errors=len(scoped_repo.error_ids),
        )
    finally:
        await engine.dispose()


@dev_app.command("re-enrich")
def dev_re_enrich(
    company_id: Annotated[
        str | None,
        typer.Option("--company-id", help="Scope re-enrichment to one company ID."),
    ] = None,
    limit: Annotated[
        int | None,
        typer.Option("--limit", min=1, help="Maximum number of jobs to process."),
    ] = None,
    only_missing_decision: Annotated[
        bool,
        typer.Option(
            "--only-missing-decision/--all-pending",
            help="Target jobs where decision_model_version is NULL (default: True).",
        ),
    ] = True,
    force: Annotated[
        bool,
        typer.Option("--force", help="Re-run enrichment even on already-classified jobs."),
    ] = False,
) -> None:
    """Re-run enrichment and decision classification on stored SQLite jobs in place."""
    summary = asyncio.run(
        execute_re_enrich(
            company_id=company_id,
            limit=limit,
            only_missing_decision=only_missing_decision,
            force=force,
        )
    )
    typer.echo(
        f"re-enrich summary: processed={summary.processed} "
        f"enriched={summary.enriched} "
        f"escalated_to_generative={summary.escalated_to_generative} "
        f"errors={summary.errors}"
    )


@dev_app.command("export-openapi")
def dev_export_openapi(
    output_path: Annotated[Path, typer.Argument(help="Destination path for openapi.json.")],
) -> None:
    """Export FastAPI OpenAPI schema offline without starting the server."""
    from applygator.api.app import create_app

    fastapi_app = create_app()
    schema = fastapi_app.openapi()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(schema, indent=2), encoding="utf-8")
    typer.echo(f"Exported OpenAPI schema to {output_path}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
