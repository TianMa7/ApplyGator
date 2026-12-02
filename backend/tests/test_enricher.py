"""Offline unit tests for deterministic job enrichment rules."""

from __future__ import annotations

from applygator.core.schemas import PositionType, WorkType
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
