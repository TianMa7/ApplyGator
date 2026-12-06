"""ApplyGator Typer CLI entrypoint."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer
import uvicorn

from applygator.core.config import AppSettings, load_companies_config, unwrap_secret
from applygator.core.schemas import (
    EnrichedFields,
    EnrichmentStatus,
    JobDetail,
)
from applygator.core.storage import (
    StorageRepository,
    create_engine_and_sessionmaker,
    init_db,
)
from applygator.devtools.dry_run import execute_dry_run, format_dry_run_report
from applygator.devtools.inspector import (
    _inspect_workday_url as _inspect_workday_url,
)
from applygator.devtools.inspector import (
    format_inspect_report,
    inspect_careers_url,
)
from applygator.devtools.inspector import (
    format_workday_inspect_report as format_workday_inspect_report,
)
from applygator.devtools.inspector import (
    parse_workday_url as parse_workday_url,
)
from applygator.devtools.inspector import (
    probe_workday_board as probe_workday_board,
)
from applygator.enricher import AIEnricher, DecisionEnricher, EnrichmentPipeline

logger = logging.getLogger(__name__)

app = typer.Typer(name="applygator", help="ApplyGator job aggregator CLI.")
dev_app = typer.Typer(name="dev", help="Developer inspection and offline schema tools.")
app.add_typer(dev_app, name="dev")


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind host.")] = "127.0.0.1",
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
        except Exception as exc:
            logger.warning(
                "Workday probe failed for %s; falling back to HTML inspection: %s",
                careers_url,
                exc,
            )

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
    """Adapter streaming keyset-paginated JobDetail batches to EnrichmentPipeline."""

    def __init__(
        self,
        repo: StorageRepository,
        *,
        company_id: str | None = None,
        limit: int | None = None,
        only_missing_decision: bool = True,
        force: bool = False,
    ) -> None:
        self._repo = repo
        self._company_id = company_id
        self._remaining = limit
        self._only_missing_decision = only_missing_decision
        self._force = force
        self._after_id = 0
        self.enriched_ids: set[int] = set()
        self.error_ids: set[int] = set()

    async def get_retryable_enrichment_jobs(self, limit: int = 50) -> list[JobDetail]:
        if self._remaining is not None and self._remaining <= 0:
            return []
        batch_limit = limit if self._remaining is None else min(limit, self._remaining)
        batch = await self._repo.list_jobs_for_reenrich(
            company_id=self._company_id,
            only_missing_decision=self._only_missing_decision,
            force=self._force,
            after_id=self._after_id,
            limit=batch_limit,
        )
        if batch:
            self._after_id = batch[-1].id
            if self._remaining is not None:
                self._remaining -= len(batch)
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

    async def apply_full_enrichment(
        self,
        job_id: int,
        fields: EnrichedFields,
        *,
        enrichment_status: EnrichmentStatus = EnrichmentStatus.DONE,
    ) -> None:
        await self._repo.apply_full_enrichment(
            job_id, fields, enrichment_status=enrichment_status
        )
        if enrichment_status == EnrichmentStatus.FAILED:
            self.error_ids.add(job_id)
        else:
            self.enriched_ids.add(job_id)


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

        effective_ai = ai_enricher or AIEnricher(
            api_key=unwrap_secret(app_settings.ai_api_key),
            model=app_settings.ai_model,
            base_url=app_settings.ai_base_url,
            rpm=app_settings.ai_rpm,
        )
        effective_decision = decision_enricher or DecisionEnricher(
            api_key=unwrap_secret(app_settings.gemini_api_key),
            model=app_settings.decision_model,
            internship_threshold=app_settings.internship_probability_threshold,
            rpm=app_settings.decision_rpm,
        )
        scoped_repo = _ScopedReEnrichRepository(
            repo,
            company_id=company_id,
            limit=limit,
            only_missing_decision=only_missing_decision,
            force=force,
        )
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
