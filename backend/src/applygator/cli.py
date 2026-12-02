"""ApplyGator Typer CLI entrypoint."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

import typer
import uvicorn

from applygator.core.config import AppSettings, load_companies_config
from applygator.core.http import HttpClient
from applygator.devtools.dry_run import run_dry_run
from applygator.devtools.inspector import derive_company_id, detect_ats, save_snapshot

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
    slug = company_id or derive_company_id(careers_url)

    async def _fetch() -> str:
        async with HttpClient() as client:
            return await client.get_text(careers_url)

    html = asyncio.run(_fetch())
    ats = detect_ats(careers_url, html)
    saved = save_snapshot(slug, html, ext="html")
    typer.echo(f"Saved snapshot: {saved}")
    typer.echo(f"Detected ATS: {ats or 'none (custom fetcher candidate)'}")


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

    outcome = asyncio.run(run_dry_run(match))
    typer.echo(
        f"Jobs found: {len(outcome.jobs)} | Pages: {outcome.stats.pages_fetched} "
        f"| Error: {outcome.error}"
    )
    for job in outcome.jobs[:3]:
        typer.echo(f" - {job.title} ({job.location or 'N/A'}) -> {job.canonical_url}")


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
