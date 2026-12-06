"""Idempotent SQLite startup migrations for ApplyGator."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

_JOBS_V12_COLUMNS: tuple[tuple[str, str], ...] = (
    ("department", "VARCHAR(256)"),
    ("team", "VARCHAR(256)"),
    ("employment_type", "VARCHAR(128)"),
    ("workplace_type", "VARCHAR(64)"),
    ("pay_min", "FLOAT"),
    ("pay_max", "FLOAT"),
    ("pay_currency", "VARCHAR(8)"),
    ("pay_period", "VARCHAR(16)"),
    ("pay_raw", "VARCHAR(256)"),
    ("is_internship", "BOOLEAN"),
    ("internship_probability", "FLOAT"),
    ("internship_terms_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("duration_months_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("disciplines_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("country", "VARCHAR(16)"),
    ("us_citizen_required", "BOOLEAN"),
    ("decision_model_version", "VARCHAR(64)"),
    ("last_seen_at", "DATETIME"),
    ("missed_sync_count", "INTEGER NOT NULL DEFAULT 0"),
    ("is_active", "BOOLEAN NOT NULL DEFAULT 1"),
)

_JOBS_V12_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS ix_jobs_is_internship ON jobs (is_internship)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_is_active ON jobs (is_active)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_country ON jobs (country)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_us_citizen_required ON jobs (us_citizen_required)",
    (
        "CREATE INDEX IF NOT EXISTS ix_jobs_v12_facets "
        "ON jobs (is_active, is_internship, workplace_type, pay_min)"
    ),
)


def migrate_sqlite_schema(conn: Connection) -> None:
    """Idempotently add v1.2.0 columns and indexes to an existing SQLite database.

    Safe to run repeatedly on both fresh databases and existing v1.1.0 SQLite files
    without touching user-owned `status` or `is_saved` data.
    """
    if conn.dialect.name != "sqlite":
        return

    table_info = conn.execute(text("PRAGMA table_info(jobs)")).fetchall()
    if not table_info:
        return

    existing_columns = {str(row[1]) for row in table_info}
    added_columns: set[str] = set()

    for col_name, col_ddl in _JOBS_V12_COLUMNS:
        if col_name not in existing_columns:
            conn.execute(text(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_ddl}"))
            added_columns.add(col_name)

    # Backfill newly added lifecycle columns from v1.1.0 equivalents once.
    if "missed_sync_count" in added_columns and "missed_runs" in existing_columns:
        conn.execute(text("UPDATE jobs SET missed_sync_count = COALESCE(missed_runs, 0)"))

    if "is_active" in added_columns and "company_state" in existing_columns:
        conn.execute(
            text(
                "UPDATE jobs SET is_active = "
                "CASE WHEN company_state = 'active' THEN 1 ELSE 0 END"
            )
        )

    for index_ddl in _JOBS_V12_INDEXES:
        conn.execute(text(index_ddl))

    companies_info = conn.execute(text("PRAGMA table_info(companies)")).fetchall()
    if companies_info:
        company_columns = {str(row[1]) for row in companies_info}
        if "size_tier" not in company_columns:
            conn.execute(text("ALTER TABLE companies ADD COLUMN size_tier VARCHAR(16)"))
