"""Import attempt receipts, preserved conflict artifacts, audit events.

Revision ID: 0001_attempts_audit
Revises:
Create Date: 2026-12-19

Frozen: never edit a released revision; add a new one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001_attempts_audit"
down_revision = None
branch_labels = None
depends_on = None

S = "walloc"
RUNTIME = "walloc_runtime"
TABLES = ("import_attempt", "import_attempt_artifact", "audit_event")
HEX = "~ '^[0-9a-f]{64}$'"
OUTCOMES = (
    "'inserted', 'replayed', 'rejected_conflict', 'rejected_inconsistent', "
    "'rejected_integrity', 'rejected_unsupported', 'rejected_unrepresentable', 'failed'"
)
ARTIFACTS = (
    "'manifest.json', 'staged.jsonl', 'quarantine.jsonl', 'profile.json', "
    "'crosswalk_proposed.csv', 'artifacts.sha256'"
)
ACTIONS = (
    "'import.inserted', 'import.replayed', 'import.conflict', 'import.rejected', "
    "'import.failed', 'import.outcome_confirmed'"
)


def _uuid() -> sa.Uuid[str]:
    return sa.Uuid(as_uuid=False)


def _append_only(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {S}.{table} "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.forbid_mutation()"
    )
    op.execute(
        f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {S}.{table} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {S}.forbid_mutation()"
    )
    op.execute(f"REVOKE ALL ON {S}.{table} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT ON {S}.{table} TO {RUNTIME}")


def _require_empty(tables: tuple[str, ...]) -> None:
    if context.config.attributes.get("allow_data_loss"):
        return
    bind = op.get_bind()
    for table in tables:
        if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {S}.{table})")).scalar():
            raise RuntimeError(
                f"{S}.{table} holds rows; downgrade would destroy import history. "
                "Use a disposable database, or pass allow_data_loss explicitly."
            )


def upgrade() -> None:
    exists = op.get_bind().execute(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": RUNTIME}
    )
    if exists.scalar() is None:
        raise RuntimeError(
            f"role {RUNTIME} does not exist; provision roles first (docs/m1a-storage.md)"
        )
    op.execute(
        f"""
        CREATE FUNCTION {S}.forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '{S}.%: % is not allowed; import history is append-only',
                TG_TABLE_NAME, TG_OP USING ERRCODE = 'restrict_violation';
        END
        $$
        """
    )
    op.execute(f"GRANT USAGE ON SCHEMA {S} TO {RUNTIME}")

    op.create_table(
        "import_attempt",
        sa.Column("attempt_id", _uuid(), primary_key=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("claimed_batch_id", _uuid(), nullable=True),
        sa.Column("artifact_fingerprint", sa.Text(), nullable=True),
        sa.Column("conflict_class", sa.Text(), nullable=True),
        sa.Column("conflict_paths", JSONB(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("failure_stage", sa.Text(), nullable=True),
        sa.Column("diagnostics", JSONB(), nullable=False),
        sa.Column("actor_label", sa.Text(), nullable=False),
        sa.Column("actor_authenticated", sa.Boolean(), nullable=False),
        sa.Column("source_label", sa.Text(), nullable=True),
        sa.Column("tool_version", sa.Text(), nullable=False),
        sa.Column("trace_id", _uuid(), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(f"outcome IN ({OUTCOMES})", name="ck_import_attempt_outcome"),
        sa.CheckConstraint(
            "conflict_class IS NULL OR conflict_class IN "
            "('provenance_only', 'content', 'unclassified')",
            name="ck_import_attempt_conflict_class",
        ),
        sa.CheckConstraint(
            "(outcome = 'rejected_conflict') = (conflict_class IS NOT NULL)",
            name="ck_import_attempt_conflict_only_on_conflict",
        ),
        sa.CheckConstraint(
            "(outcome IN ('inserted', 'replayed')) = (error_code IS NULL)",
            name="ck_import_attempt_error_code",
        ),
        sa.CheckConstraint(
            "outcome NOT IN ('inserted', 'replayed', 'rejected_conflict') "
            "OR (claimed_batch_id IS NOT NULL AND artifact_fingerprint IS NOT NULL)",
            name="ck_import_attempt_batch_known",
        ),
        sa.CheckConstraint(
            f"artifact_fingerprint IS NULL OR artifact_fingerprint {HEX}",
            name="ck_import_attempt_fingerprint",
        ),
        sa.CheckConstraint("btrim(actor_label) <> ''", name="ck_import_attempt_actor"),
        sa.CheckConstraint("NOT actor_authenticated", name="ck_import_attempt_actor_self_declared"),
        sa.UniqueConstraint(
            "attempt_id", "outcome", "claimed_batch_id", name="uq_import_attempt_outcome_batch"
        ),
        schema=S,
    )
    op.create_index(
        "ix_import_attempt_batch", "import_attempt", ["claimed_batch_id", "recorded_at"], schema=S
    )
    op.create_index(
        "uq_import_attempt_one_insert_per_batch",
        "import_attempt",
        ["claimed_batch_id"],
        unique=True,
        schema=S,
        postgresql_where=sa.text("outcome = 'inserted'"),
    )

    op.create_table(
        "import_attempt_artifact",
        sa.Column("attempt_id", _uuid(), primary_key=True),
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["attempt_id"], [f"{S}.import_attempt.attempt_id"], name="fk_attempt_artifact_attempt"
        ),
        sa.CheckConstraint(f"name IN ({ARTIFACTS})", name="ck_attempt_artifact_name"),
        sa.CheckConstraint(
            "sha256 = encode(sha256(content), 'hex')", name="ck_attempt_artifact_digest"
        ),
        sa.CheckConstraint("size_bytes = octet_length(content)", name="ck_attempt_artifact_size"),
        schema=S,
    )

    op.create_table(
        "audit_event",
        sa.Column("event_id", _uuid(), primary_key=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("actor_label", sa.Text(), nullable=False),
        sa.Column("actor_authenticated", sa.Boolean(), nullable=False),
        sa.Column("attempt_id", _uuid(), nullable=True),
        sa.Column("batch_id", _uuid(), nullable=True),
        sa.Column("trace_id", _uuid(), nullable=False),
        sa.Column("detail", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["attempt_id"], [f"{S}.import_attempt.attempt_id"], name="fk_audit_event_attempt"
        ),
        sa.CheckConstraint(f"action IN ({ACTIONS})", name="ck_audit_event_action"),
        sa.CheckConstraint("btrim(actor_label) <> ''", name="ck_audit_event_actor"),
        sa.CheckConstraint("NOT actor_authenticated", name="ck_audit_event_actor_self_declared"),
        schema=S,
    )
    op.create_index("ix_audit_event_batch", "audit_event", ["batch_id", "occurred_at"], schema=S)
    op.create_index("ix_audit_event_attempt", "audit_event", ["attempt_id"], schema=S)

    for table in TABLES:
        _append_only(table)


def downgrade() -> None:
    _require_empty(TABLES)
    for table in reversed(TABLES):
        op.drop_table(table, schema=S)
    op.execute(f"DROP FUNCTION {S}.forbid_mutation()")
    op.execute(f"REVOKE USAGE ON SCHEMA {S} FROM {RUNTIME}")
