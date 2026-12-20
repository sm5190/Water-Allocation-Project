"""SQLAlchemy Core description of the M1a schema.

The Alembic revisions under ``migrations/versions`` are the source of truth for
the database. This module mirrors them for inserts and queries, and the drift
test (``alembic check``) proves the two agree.

Identity of an occurrence: ``(batch_id, record_id)``. ``record_id`` is the M0
Import Record ID (file digest, sheet, ordinal) and is deliberately not unique
on its own: the same physical row appears once per batch that reads it.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA = "walloc"
RUNTIME_ROLE = "walloc_runtime"

metadata = sa.MetaData(schema=SCHEMA)

ARTIFACT_FILES = (
    "manifest.json",
    "staged.jsonl",
    "quarantine.jsonl",
    "profile.json",
    "crosswalk_proposed.csv",
    "artifacts.sha256",
)
KINDS = ("rule_register", "search_log", "historical_source_log")
DISPOSITIONS = ("staged", "quarantined")
RECORD_SHAPES = ("parsed", "fragment")
SEVERITIES = ("error", "warning", "info")
CATEGORIES = (
    "structural",
    "legacy_inconsistency",
    "research_uncertainty",
    "unresolved_requirement",
    "observation",
)
RULE_ID_CLASSES = (
    "unique",
    "within_sheet_duplicate",
    "cross_sheet_collision",
    "within_and_cross",
    "missing",
    "not_positive_integer",
)
OUTCOMES = (
    "inserted",
    "replayed",
    "rejected_conflict",
    "rejected_inconsistent",
    "rejected_integrity",
    "rejected_unsupported",
    "rejected_unrepresentable",
    "failed",
)
CONFLICT_CLASSES = ("provenance_only", "content", "unclassified")
AUDIT_ACTIONS = (
    "import.inserted",
    "import.replayed",
    "import.conflict",
    "import.rejected",
    "import.failed",
    "import.outcome_confirmed",
)

# Rows of these tables may only be inserted by the transaction that created their
# batch (or, for preserved conflict artifacts, their rejected_conflict attempt).
SEALED_TABLES = (
    "import_artifact",
    "import_file",
    "import_rejected_input",
    "import_record",
    "import_issue",
    "crosswalk_proposal",
    "import_attempt_artifact",
)

# Every table is append-only: rows are inserted once and never updated or deleted.
APPEND_ONLY_TABLES = (
    "import_attempt",
    "import_attempt_artifact",
    "audit_event",
    "import_batch",
    "import_artifact",
    "import_file",
    "import_rejected_input",
    "import_record",
    "import_issue",
    "crosswalk_proposal",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


HEX64 = "~ '^[0-9a-f]{64}$'"


def _uuid() -> sa.Uuid[str]:
    return sa.Uuid(as_uuid=False)


def _now() -> sa.TextClause:
    return sa.text("now()")


import_attempt = sa.Table(
    "import_attempt",
    metadata,
    sa.Column("attempt_id", _uuid(), primary_key=True),
    sa.Column("outcome", sa.Text(), nullable=False),
    sa.Column("claimed_batch_id", _uuid(), nullable=True),
    sa.Column("artifact_fingerprint", sa.Text(), nullable=True),
    sa.Column("conflict_class", sa.Text(), nullable=True),
    sa.Column("conflict_paths", JSONB(none_as_null=True), nullable=True),
    sa.Column("error_code", sa.Text(), nullable=True),
    sa.Column("failure_stage", sa.Text(), nullable=True),
    sa.Column("diagnostics", JSONB(none_as_null=True), nullable=False),
    sa.Column("actor_label", sa.Text(), nullable=False),
    sa.Column("actor_authenticated", sa.Boolean(), nullable=False),
    sa.Column("source_label", sa.Text(), nullable=True),
    sa.Column("tool_version", sa.Text(), nullable=False),
    sa.Column("trace_id", _uuid(), nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
    # Stamped by trigger (0004): the transaction that created the row; seals its children.
    sa.Column("created_txid", sa.BigInteger(), nullable=False),
    sa.CheckConstraint("created_txid > 0", name="ck_import_attempt_created_txid"),
    sa.CheckConstraint(_in("outcome", OUTCOMES), name="ck_import_attempt_outcome"),
    sa.CheckConstraint(
        f"conflict_class IS NULL OR {_in('conflict_class', CONFLICT_CLASSES)}",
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
        f"artifact_fingerprint IS NULL OR artifact_fingerprint {HEX64}",
        name="ck_import_attempt_fingerprint",
    ),
    sa.CheckConstraint("btrim(actor_label) <> ''", name="ck_import_attempt_actor"),
    sa.CheckConstraint("NOT actor_authenticated", name="ck_import_attempt_actor_self_declared"),
    sa.UniqueConstraint(
        "attempt_id", "outcome", "claimed_batch_id", name="uq_import_attempt_outcome_batch"
    ),
    sa.Index("ix_import_attempt_batch", "claimed_batch_id", "recorded_at"),
    sa.Index(
        "uq_import_attempt_one_insert_per_batch",
        "claimed_batch_id",
        unique=True,
        postgresql_where=sa.text("outcome = 'inserted'"),
    ),
)

import_attempt_artifact = sa.Table(
    "import_attempt_artifact",
    metadata,
    sa.Column(
        "attempt_id",
        _uuid(),
        sa.ForeignKey("import_attempt.attempt_id", name="fk_attempt_artifact_attempt"),
        primary_key=True,
    ),
    sa.Column("name", sa.Text(), primary_key=True),
    sa.Column("sha256", sa.Text(), nullable=False),
    sa.Column("size_bytes", sa.BigInteger(), nullable=False),
    sa.Column("content", sa.LargeBinary(), nullable=False),
    sa.CheckConstraint(_in("name", ARTIFACT_FILES), name="ck_attempt_artifact_name"),
    sa.CheckConstraint(
        "sha256 = encode(sha256(content), 'hex')", name="ck_attempt_artifact_digest"
    ),
    sa.CheckConstraint("size_bytes = octet_length(content)", name="ck_attempt_artifact_size"),
)

audit_event = sa.Table(
    "audit_event",
    metadata,
    sa.Column("event_id", _uuid(), primary_key=True),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
    sa.Column("action", sa.Text(), nullable=False),
    sa.Column("actor_label", sa.Text(), nullable=False),
    sa.Column("actor_authenticated", sa.Boolean(), nullable=False),
    sa.Column(
        "attempt_id",
        _uuid(),
        sa.ForeignKey("import_attempt.attempt_id", name="fk_audit_event_attempt"),
        nullable=True,
    ),
    sa.Column("batch_id", _uuid(), nullable=True),
    sa.Column("trace_id", _uuid(), nullable=False),
    sa.Column("detail", JSONB(none_as_null=True), nullable=False),
    sa.CheckConstraint(_in("action", AUDIT_ACTIONS), name="ck_audit_event_action"),
    sa.CheckConstraint("btrim(actor_label) <> ''", name="ck_audit_event_actor"),
    sa.CheckConstraint("NOT actor_authenticated", name="ck_audit_event_actor_self_declared"),
    sa.Index("ix_audit_event_batch", "batch_id", "occurred_at"),
    sa.Index("ix_audit_event_attempt", "attempt_id"),
)

import_batch = sa.Table(
    "import_batch",
    metadata,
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
    sa.Column("manifest", JSONB(none_as_null=True), nullable=True),
    sa.Column("manifest_projection_complete", sa.Boolean(), nullable=False),
    sa.Column("load_attempt_id", _uuid(), nullable=False),
    sa.Column("load_outcome", sa.Text(), nullable=False),
    sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=_now()),
    # Stamped by trigger (0004): the transaction that created the batch; seals its children.
    sa.Column("created_txid", sa.BigInteger(), nullable=False),
    sa.CheckConstraint("created_txid > 0", name="ck_import_batch_created_txid"),
    sa.CheckConstraint(f"artifact_fingerprint {HEX64}", name="ck_import_batch_fingerprint"),
    sa.CheckConstraint(f"manifest_sha256 {HEX64}", name="ck_import_batch_manifest_sha"),
    sa.CheckConstraint(f"contract_sha256 {HEX64}", name="ck_import_batch_contract_sha"),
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
            "import_attempt.attempt_id",
            "import_attempt.outcome",
            "import_attempt.claimed_batch_id",
        ],
        name="fk_import_batch_inserting_attempt",
    ),
)

import_artifact = sa.Table(
    "import_artifact",
    metadata,
    sa.Column(
        "batch_id",
        _uuid(),
        sa.ForeignKey("import_batch.batch_id", name="fk_import_artifact_batch"),
        primary_key=True,
    ),
    sa.Column("name", sa.Text(), primary_key=True),
    sa.Column("sha256", sa.Text(), nullable=False),
    sa.Column("size_bytes", sa.BigInteger(), nullable=False),
    sa.Column("content", sa.LargeBinary(), nullable=False),
    sa.CheckConstraint(_in("name", ARTIFACT_FILES), name="ck_import_artifact_name"),
    sa.CheckConstraint("sha256 = encode(sha256(content), 'hex')", name="ck_import_artifact_digest"),
    sa.CheckConstraint("size_bytes = octet_length(content)", name="ck_import_artifact_size"),
)

import_file = sa.Table(
    "import_file",
    metadata,
    sa.Column(
        "batch_id",
        _uuid(),
        sa.ForeignKey("import_batch.batch_id", name="fk_import_file_batch"),
        primary_key=True,
    ),
    sa.Column("sheet", sa.Text(collation="C"), primary_key=True),
    sa.Column("kind", sa.Text(collation="C"), nullable=False),
    sa.Column("file_sha256", sa.Text(), nullable=False),
    sa.Column("file_name", sa.Text(), nullable=False),
    sa.Column("size_bytes", sa.BigInteger(), nullable=False),
    sa.Column("encoding_declared", sa.Text(), nullable=False),
    sa.Column("encoding_used", sa.Text(), nullable=False),
    sa.Column("date_format", sa.Text(), nullable=True),
    sa.Column("bom", sa.Boolean(), nullable=False),
    sa.Column("line_endings", JSONB(none_as_null=True), nullable=True),
    sa.Column("has_header", sa.Boolean(), nullable=False),
    sa.Column("header_profile", JSONB(none_as_null=True), nullable=True),
    sa.Column("file_issues", JSONB(none_as_null=True), nullable=True),
    sa.Column("padding_ordinal_ranges", JSONB(none_as_null=True), nullable=False),
    sa.Column("physical_records", sa.Integer(), nullable=False),
    sa.Column("staged_count", sa.Integer(), nullable=False),
    sa.Column("quarantined_count", sa.Integer(), nullable=False),
    sa.Column("fragment_count", sa.Integer(), nullable=False),
    sa.Column("padding_count", sa.Integer(), nullable=False),
    sa.Column("projection_complete", sa.Boolean(), nullable=False),
    sa.Column("unrepresentable_columns", JSONB(none_as_null=True), nullable=False),
    sa.CheckConstraint(_in("kind", KINDS), name="ck_import_file_kind"),
    sa.CheckConstraint(f"file_sha256 {HEX64}", name="ck_import_file_sha"),
    sa.CheckConstraint(
        "size_bytes >= 0 AND physical_records >= 0 AND staged_count >= 0 "
        "AND quarantined_count >= 0 AND fragment_count >= 0 AND padding_count >= 0",
        name="ck_import_file_counts",
    ),
    sa.CheckConstraint(
        "has_header OR header_profile IS NULL", name="ck_import_file_header_profile"
    ),
    sa.CheckConstraint(
        "projection_complete = (jsonb_array_length(unrepresentable_columns) = 0)",
        name="ck_import_file_projection_flag",
    ),
    sa.CheckConstraint(
        "NOT projection_complete OR (line_endings IS NOT NULL AND file_issues IS NOT NULL "
        "AND (header_profile IS NOT NULL OR NOT has_header))",
        name="ck_import_file_complete_projection",
    ),
    sa.UniqueConstraint(
        "batch_id", "sheet", "kind", "file_sha256", name="uq_import_file_sheet_kind_digest"
    ),
    sa.Index("ix_import_file_digest", "file_sha256"),
)

import_rejected_input = sa.Table(
    "import_rejected_input",
    metadata,
    sa.Column(
        "batch_id",
        _uuid(),
        sa.ForeignKey("import_batch.batch_id", name="fk_rejected_input_batch"),
        primary_key=True,
    ),
    sa.Column("sheet", sa.Text(collation="C"), primary_key=True),
    sa.Column("sha256", sa.Text(), nullable=False),
    sa.Column("reason", sa.Text(), nullable=False),
    sa.Column("entry", JSONB(none_as_null=True), nullable=False),
    sa.CheckConstraint(f"sha256 {HEX64}", name="ck_rejected_input_sha"),
)

import_record = sa.Table(
    "import_record",
    metadata,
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
    sa.Column("raw_cells", JSONB(none_as_null=True), nullable=True),
    sa.Column("raw_text", sa.Text(), nullable=True),
    sa.Column("fields", JSONB(none_as_null=True), nullable=True),
    sa.Column("extra", JSONB(none_as_null=True), nullable=True),
    sa.Column("normalized", JSONB(none_as_null=True), nullable=True),
    sa.Column("legacy_keys", JSONB(none_as_null=True), nullable=True),
    sa.Column("projection_complete", sa.Boolean(), nullable=False),
    sa.Column("unrepresentable_columns", JSONB(none_as_null=True), nullable=False),
    sa.CheckConstraint(_in("kind", KINDS), name="ck_import_record_kind"),
    sa.CheckConstraint(_in("disposition", DISPOSITIONS), name="ck_import_record_disposition"),
    sa.CheckConstraint(_in("record_shape", RECORD_SHAPES), name="ck_import_record_shape"),
    sa.CheckConstraint("ordinal >= 1", name="ck_import_record_ordinal"),
    sa.CheckConstraint(
        "byte_end >= byte_start AND line_end >= line_start AND artifact_line >= 1",
        name="ck_import_record_locations",
    ),
    sa.CheckConstraint(
        f"source_file_sha256 {HEX64} AND record_sha256 {HEX64} AND line_sha256 {HEX64} "
        f"AND (content_sha256 IS NULL OR content_sha256 {HEX64})",
        name="ck_import_record_digests",
    ),
    sa.CheckConstraint(
        "artifact_name = CASE disposition WHEN 'staged' THEN 'staged.jsonl' "
        "ELSE 'quarantine.jsonl' END",
        name="ck_import_record_artifact",
    ),
    # Fragment: always quarantined, never parsed fields or a content hash.
    sa.CheckConstraint(
        "record_shape <> 'fragment' OR (disposition = 'quarantined' AND content_sha256 IS NULL "
        "AND fields IS NULL AND raw_cells IS NULL AND extra IS NULL)",
        name="ck_import_record_fragment",
    ),
    sa.CheckConstraint(
        "record_shape <> 'fragment' OR NOT projection_complete OR raw_text IS NOT NULL",
        name="ck_import_record_fragment_text",
    ),
    # Parsed: content hash always present, no fragment text; complete projections carry
    # every parsed column. An incomplete projection keeps IDs, hashes and locators.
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
    sa.CheckConstraint(
        "projection_complete = (jsonb_array_length(unrepresentable_columns) = 0)",
        name="ck_import_record_projection_flag",
    ),
    sa.UniqueConstraint("batch_id", "sheet", "ordinal", name="uq_import_record_sheet_ordinal"),
    sa.UniqueConstraint(
        "batch_id", "record_id", "kind", "disposition", name="uq_import_record_kind_disposition"
    ),
    sa.ForeignKeyConstraint(
        ["batch_id", "sheet", "kind", "source_file_sha256"],
        [
            "import_file.batch_id",
            "import_file.sheet",
            "import_file.kind",
            "import_file.file_sha256",
        ],
        name="fk_import_record_file",
    ),
    sa.Index("ix_import_record_review", "batch_id", "sheet", "disposition", "ordinal"),
    sa.Index("ix_import_record_physical", "record_id"),
)

import_issue = sa.Table(
    "import_issue",
    metadata,
    sa.Column("batch_id", _uuid(), primary_key=True),
    sa.Column("record_id", _uuid(), primary_key=True),
    sa.Column("seq", sa.Integer(), primary_key=True),
    sa.Column("code", sa.Text(collation="C"), nullable=False),
    sa.Column("severity", sa.Text(), nullable=False),
    sa.Column("category", sa.Text(), nullable=False),
    sa.Column("field", sa.Text(), nullable=True),
    sa.Column("detail", sa.Text(), nullable=True),
    sa.Column("projection_complete", sa.Boolean(), nullable=False),
    sa.Column("unrepresentable_columns", JSONB(none_as_null=True), nullable=False),
    sa.CheckConstraint("seq >= 0", name="ck_import_issue_seq"),
    sa.CheckConstraint(_in("severity", SEVERITIES), name="ck_import_issue_severity"),
    sa.CheckConstraint(_in("category", CATEGORIES), name="ck_import_issue_category"),
    sa.CheckConstraint(
        "NOT projection_complete OR detail IS NOT NULL", name="ck_import_issue_detail"
    ),
    sa.CheckConstraint(
        "projection_complete = (jsonb_array_length(unrepresentable_columns) = 0)",
        name="ck_import_issue_projection_flag",
    ),
    sa.ForeignKeyConstraint(
        ["batch_id", "record_id"],
        ["import_record.batch_id", "import_record.record_id"],
        name="fk_import_issue_record",
    ),
    sa.Index("ix_import_issue_code", "batch_id", "code", "severity"),
)

crosswalk_proposal = sa.Table(
    "crosswalk_proposal",
    metadata,
    sa.Column("batch_id", _uuid(), primary_key=True),
    sa.Column("record_id", _uuid(), primary_key=True),
    sa.Column("kind", sa.Text(collation="C"), nullable=False),
    sa.Column("disposition", sa.Text(), nullable=False),
    sa.Column("rule_id_class", sa.Text(), nullable=False),
    sa.Column("workbook_rule_id", sa.Text(), nullable=True),
    sa.Column("provision_id", sa.Text(), nullable=True),
    sa.Column("country", sa.Text(), nullable=True),
    sa.Column("sheets_using_rule_id", sa.Text(), nullable=True),
    sa.Column("proposed_action", sa.Text(), nullable=False),
    sa.Column("projection_complete", sa.Boolean(), nullable=False),
    sa.Column("unrepresentable_columns", JSONB(none_as_null=True), nullable=False),
    sa.CheckConstraint("kind = 'rule_register'", name="ck_crosswalk_kind"),
    sa.CheckConstraint(_in("rule_id_class", RULE_ID_CLASSES), name="ck_crosswalk_class"),
    sa.CheckConstraint(
        "projection_complete = (jsonb_array_length(unrepresentable_columns) = 0)",
        name="ck_crosswalk_projection_flag",
    ),
    sa.CheckConstraint(
        "NOT projection_complete OR (workbook_rule_id IS NOT NULL AND provision_id IS NOT NULL "
        "AND country IS NOT NULL AND sheets_using_rule_id IS NOT NULL)",
        name="ck_crosswalk_complete_projection",
    ),
    sa.ForeignKeyConstraint(
        ["batch_id", "record_id", "kind", "disposition"],
        [
            "import_record.batch_id",
            "import_record.record_id",
            "import_record.kind",
            "import_record.disposition",
        ],
        name="fk_crosswalk_record",
    ),
)
