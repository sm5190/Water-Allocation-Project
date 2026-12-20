"""Import batches, exact artifacts, files, rejected inputs, record occurrences, issues.

Revision ID: 0002_import_core
Revises: 0001_attempts_audit
Create Date: 2026-12-19

An occurrence is keyed by (batch_id, record_id); record_id alone is not unique.
Frozen: never edit a released revision; add a new one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002_import_core"
down_revision = "0001_attempts_audit"
branch_labels = None
depends_on = None

S = "walloc"
RUNTIME = "walloc_runtime"
TABLES = (
    "import_batch",
    "import_artifact",
    "import_file",
    "import_rejected_input",
    "import_record",
    "import_issue",
)
HEX = "~ '^[0-9a-f]{64}$'"
KINDS = "'rule_register', 'search_log', 'historical_source_log'"
ARTIFACTS = (
    "'manifest.json', 'staged.jsonl', 'quarantine.jsonl', 'profile.json', "
    "'crosswalk_proposed.csv', 'artifacts.sha256'"
)
CATEGORIES = (
    "'structural', 'legacy_inconsistency', 'research_uncertainty', "
    "'unresolved_requirement', 'observation'"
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


def _projection_flag(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        "projection_complete = (jsonb_array_length(unrepresentable_columns) = 0)",
        name=f"ck_{table}_projection_flag",
    )


def upgrade() -> None:
    op.create_table(
        "import_batch",
        sa.Column("batch_id", _uuid(), primary_key=True),
        sa.Column("artifact_fingerprint", sa.Text(), nullable=False),
        sa.Column("manifest_sha256", sa.Text(), nullable=False),
        sa.Column("contract_version", sa.Text(), nullable=False),
        sa.Column("contract_sha256", sa.Text(), nullable=False),
        sa.Column("tool_version", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("files_count", sa.Integer(), nullable=False),
        sa.Column("staged_count", sa.Integer(), nullable=False),
        sa.Column("quarantined_count", sa.Integer(), nullable=False),
        sa.Column("empty_padding_count", sa.Integer(), nullable=False),
        sa.Column("manifest", JSONB(), nullable=True),
        sa.Column("manifest_projection_complete", sa.Boolean(), nullable=False),
        sa.Column("load_attempt_id", _uuid(), nullable=False),
        sa.Column("load_outcome", sa.Text(), nullable=False),
        sa.Column(
            "loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
        ),
        sa.CheckConstraint(f"artifact_fingerprint {HEX}", name="ck_import_batch_fingerprint"),
        sa.CheckConstraint(f"manifest_sha256 {HEX}", name="ck_import_batch_manifest_sha"),
        sa.CheckConstraint(f"contract_sha256 {HEX}", name="ck_import_batch_contract_sha"),
        sa.CheckConstraint("mode = 'legacy'", name="ck_import_batch_mode"),
        sa.CheckConstraint(
            "files_count >= 0 AND staged_count >= 0 AND quarantined_count >= 0 "
            "AND empty_padding_count >= 0",
            name="ck_import_batch_counts",
        ),
        sa.CheckConstraint(
            "(manifest IS NOT NULL) = manifest_projection_complete",
            name="ck_import_batch_manifest_projection",
        ),
        sa.CheckConstraint("load_outcome = 'inserted'", name="ck_import_batch_load_outcome"),
        sa.UniqueConstraint("load_attempt_id", name="uq_import_batch_load_attempt"),
        sa.ForeignKeyConstraint(
            ["load_attempt_id", "load_outcome", "batch_id"],
            [
                f"{S}.import_attempt.attempt_id",
                f"{S}.import_attempt.outcome",
                f"{S}.import_attempt.claimed_batch_id",
            ],
            name="fk_import_batch_inserting_attempt",
        ),
        schema=S,
    )

    op.create_table(
        "import_artifact",
        sa.Column("batch_id", _uuid(), primary_key=True),
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["batch_id"], [f"{S}.import_batch.batch_id"], name="fk_import_artifact_batch"
        ),
        sa.CheckConstraint(f"name IN ({ARTIFACTS})", name="ck_import_artifact_name"),
        sa.CheckConstraint(
            "sha256 = encode(sha256(content), 'hex')", name="ck_import_artifact_digest"
        ),
        sa.CheckConstraint("size_bytes = octet_length(content)", name="ck_import_artifact_size"),
        schema=S,
    )

    op.create_table(
        "import_file",
        sa.Column("batch_id", _uuid(), primary_key=True),
        sa.Column("sheet", sa.Text(collation="C"), primary_key=True),
        sa.Column("kind", sa.Text(collation="C"), nullable=False),
        sa.Column("file_sha256", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("encoding_declared", sa.Text(), nullable=False),
        sa.Column("encoding_used", sa.Text(), nullable=False),
        sa.Column("date_format", sa.Text(), nullable=True),
        sa.Column("bom", sa.Boolean(), nullable=False),
        sa.Column("line_endings", JSONB(), nullable=True),
        sa.Column("has_header", sa.Boolean(), nullable=False),
        sa.Column("header_profile", JSONB(), nullable=True),
        sa.Column("file_issues", JSONB(), nullable=True),
        sa.Column("padding_ordinal_ranges", JSONB(), nullable=False),
        sa.Column("physical_records", sa.Integer(), nullable=False),
        sa.Column("staged_count", sa.Integer(), nullable=False),
        sa.Column("quarantined_count", sa.Integer(), nullable=False),
        sa.Column("fragment_count", sa.Integer(), nullable=False),
        sa.Column("padding_count", sa.Integer(), nullable=False),
        sa.Column("projection_complete", sa.Boolean(), nullable=False),
        sa.Column("unrepresentable_columns", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["batch_id"], [f"{S}.import_batch.batch_id"], name="fk_import_file_batch"
        ),
        sa.CheckConstraint(f"kind IN ({KINDS})", name="ck_import_file_kind"),
        sa.CheckConstraint(f"file_sha256 {HEX}", name="ck_import_file_sha"),
        sa.CheckConstraint(
            "size_bytes >= 0 AND physical_records >= 0 AND staged_count >= 0 "
            "AND quarantined_count >= 0 AND fragment_count >= 0 AND padding_count >= 0",
            name="ck_import_file_counts",
        ),
        sa.CheckConstraint(
            "has_header OR header_profile IS NULL", name="ck_import_file_header_profile"
        ),
        _projection_flag("import_file"),
        sa.CheckConstraint(
            "NOT projection_complete OR (line_endings IS NOT NULL AND file_issues IS NOT NULL "
            "AND (header_profile IS NOT NULL OR NOT has_header))",
            name="ck_import_file_complete_projection",
        ),
        sa.UniqueConstraint(
            "batch_id", "sheet", "kind", "file_sha256", name="uq_import_file_sheet_kind_digest"
        ),
        schema=S,
    )
    op.create_index("ix_import_file_digest", "import_file", ["file_sha256"], schema=S)

    op.create_table(
        "import_rejected_input",
        sa.Column("batch_id", _uuid(), primary_key=True),
        sa.Column("sheet", sa.Text(collation="C"), primary_key=True),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("entry", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["batch_id"], [f"{S}.import_batch.batch_id"], name="fk_rejected_input_batch"
        ),
        sa.CheckConstraint(f"sha256 {HEX}", name="ck_rejected_input_sha"),
        schema=S,
    )

    op.create_table(
        "import_record",
        sa.Column("batch_id", _uuid(), primary_key=True),
        sa.Column("record_id", _uuid(), primary_key=True),
        sa.Column("sheet", sa.Text(collation="C"), nullable=False),
        sa.Column("kind", sa.Text(collation="C"), nullable=False),
        sa.Column("source_file_sha256", sa.Text(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("record_shape", sa.Text(), nullable=False),
        sa.Column("disposition", sa.Text(), nullable=False),
        sa.Column("record_sha256", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=True),
        sa.Column("byte_start", sa.BigInteger(), nullable=False),
        sa.Column("byte_end", sa.BigInteger(), nullable=False),
        sa.Column("line_start", sa.Integer(), nullable=False),
        sa.Column("line_end", sa.Integer(), nullable=False),
        sa.Column("artifact_name", sa.Text(), nullable=False),
        sa.Column("artifact_line", sa.Integer(), nullable=False),
        sa.Column("line_sha256", sa.Text(), nullable=False),
        sa.Column("raw_cells", JSONB(), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("fields", JSONB(), nullable=True),
        sa.Column("extra", JSONB(), nullable=True),
        sa.Column("normalized", JSONB(), nullable=True),
        sa.Column("legacy_keys", JSONB(), nullable=True),
        sa.Column("projection_complete", sa.Boolean(), nullable=False),
        sa.Column("unrepresentable_columns", JSONB(), nullable=False),
        sa.CheckConstraint(f"kind IN ({KINDS})", name="ck_import_record_kind"),
        sa.CheckConstraint(
            "disposition IN ('staged', 'quarantined')", name="ck_import_record_disposition"
        ),
        sa.CheckConstraint("record_shape IN ('parsed', 'fragment')", name="ck_import_record_shape"),
        sa.CheckConstraint("ordinal >= 1", name="ck_import_record_ordinal"),
        sa.CheckConstraint(
            "byte_end >= byte_start AND line_end >= line_start AND artifact_line >= 1",
            name="ck_import_record_locations",
        ),
        sa.CheckConstraint(
            f"source_file_sha256 {HEX} AND record_sha256 {HEX} AND line_sha256 {HEX} "
            f"AND (content_sha256 IS NULL OR content_sha256 {HEX})",
            name="ck_import_record_digests",
        ),
        sa.CheckConstraint(
            "artifact_name = CASE disposition WHEN 'staged' THEN 'staged.jsonl' "
            "ELSE 'quarantine.jsonl' END",
            name="ck_import_record_artifact",
        ),
        sa.CheckConstraint(
            "record_shape <> 'fragment' OR (disposition = 'quarantined' "
            "AND content_sha256 IS NULL AND fields IS NULL AND raw_cells IS NULL "
            "AND extra IS NULL)",
            name="ck_import_record_fragment",
        ),
        sa.CheckConstraint(
            "record_shape <> 'fragment' OR NOT projection_complete OR raw_text IS NOT NULL",
            name="ck_import_record_fragment_text",
        ),
        sa.CheckConstraint(
            "record_shape <> 'parsed' OR (content_sha256 IS NOT NULL AND raw_text IS NULL)",
            name="ck_import_record_parsed",
        ),
        sa.CheckConstraint(
            "record_shape <> 'parsed' OR NOT projection_complete OR (raw_cells IS NOT NULL "
            "AND fields IS NOT NULL AND extra IS NOT NULL AND normalized IS NOT NULL "
            "AND legacy_keys IS NOT NULL)",
            name="ck_import_record_parsed_complete",
        ),
        _projection_flag("import_record"),
        sa.UniqueConstraint("batch_id", "sheet", "ordinal", name="uq_import_record_sheet_ordinal"),
        sa.UniqueConstraint(
            "batch_id",
            "record_id",
            "kind",
            "disposition",
            name="uq_import_record_kind_disposition",
        ),
        sa.ForeignKeyConstraint(
            ["batch_id", "sheet", "kind", "source_file_sha256"],
            [
                f"{S}.import_file.batch_id",
                f"{S}.import_file.sheet",
                f"{S}.import_file.kind",
                f"{S}.import_file.file_sha256",
            ],
            name="fk_import_record_file",
        ),
        schema=S,
    )
    op.create_index(
        "ix_import_record_review",
        "import_record",
        ["batch_id", "sheet", "disposition", "ordinal"],
        schema=S,
    )
    op.create_index("ix_import_record_physical", "import_record", ["record_id"], schema=S)

    op.create_table(
        "import_issue",
        sa.Column("batch_id", _uuid(), primary_key=True),
        sa.Column("record_id", _uuid(), primary_key=True),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("code", sa.Text(collation="C"), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("field", sa.Text(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("projection_complete", sa.Boolean(), nullable=False),
        sa.Column("unrepresentable_columns", JSONB(), nullable=False),
        sa.CheckConstraint("seq >= 0", name="ck_import_issue_seq"),
        sa.CheckConstraint(
            "severity IN ('error', 'warning', 'info')", name="ck_import_issue_severity"
        ),
        sa.CheckConstraint(f"category IN ({CATEGORIES})", name="ck_import_issue_category"),
        sa.CheckConstraint(
            "NOT projection_complete OR detail IS NOT NULL", name="ck_import_issue_detail"
        ),
        _projection_flag("import_issue"),
        sa.ForeignKeyConstraint(
            ["batch_id", "record_id"],
            [f"{S}.import_record.batch_id", f"{S}.import_record.record_id"],
            name="fk_import_issue_record",
        ),
        schema=S,
    )
    op.create_index(
        "ix_import_issue_code", "import_issue", ["batch_id", "code", "severity"], schema=S
    )

    for table in TABLES:
        _append_only(table)


def downgrade() -> None:
    _require_empty(TABLES)
    for table in reversed(TABLES):
        op.drop_table(table, schema=S)
