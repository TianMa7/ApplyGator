"""ATS detection heuristics and offline fixture snapshot saver."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse


def detect_ats(url: str, html: str | None = None) -> str | None:
    """Detect known ATS provider from careers URL or HTML content."""
    lower_url = url.lower()
    lower_html = (html or "").lower()

    if "greenhouse.io" in lower_url or "boards-api.greenhouse.io" in lower_html:
        return "greenhouse"
    if "lever.co" in lower_url or "api.lever.co" in lower_html:
        return "lever"
    if "ashbyhq.com" in lower_url or "ashbyhq.com" in lower_html:
        return "ashby"
    if "myworkdayjobs.com" in lower_url or "workday" in lower_html:
        return "workday"
    if "smartrecruiters.com" in lower_url or "smartrecruiters.com" in lower_html:
        return "smartrecruiters"
    return None


def derive_company_id(url: str) -> str:
    """Derive a filesystem-safe slug from a careers URL."""
    host = urlparse(url).netloc.lower().replace("www.", "")
    parts = [p for p in host.split(".") if p]
    return (parts[0] if parts else "company").replace("-", "_")


def save_snapshot(
    company_id: str,
    content: str,
    ext: str = "html",
    fixtures_root: Path = Path("backend/tests/fixtures"),
) -> Path:
    """Save an HTML or JSON snapshot under backend/tests/fixtures/<company_id>/."""
    target_dir = fixtures_root / company_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target_file = target_dir / f"snapshot.{ext.lstrip('.')}"
    target_file.write_text(content, encoding="utf-8")
    return target_file
