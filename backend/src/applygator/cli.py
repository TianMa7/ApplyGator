"""ApplyGator Typer CLI entrypoint."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

import typer
import uvicorn

from applygator.core.config import AppSettings, load_companies_config
from applygator.core.http import HttpClient
from applygator.devtools.dry_run import execute_dry_run, format_dry_run_report
from applygator.devtools.inspector import (
    derive_company_id,
    format_inspect_report,
    inspect_careers_url,
    save_snapshot,
)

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
