"""Crosswalk proposals (never applied), tied to Rule Register occurrences.

Revision ID: 0003_crosswalk_proposal
Revises: 0002_import_core
Create Date: 2026-12-19

Frozen: never edit a released revision; add a new one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003_crosswalk_proposal"
down_revision = "0002_import_core"
branch_labels = None
depends_on = None

S = "walloc"
RUNTIME = "walloc_runtime"
TABLE = "crosswalk_proposal"
CLASSES = (
    "'unique', 'within_sheet_duplicate', 'cross_sheet_collision', 'within_and_cross', "
    "'missing', 'not_positive_integer'"
)


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("batch_id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("record_id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("kind", sa.Text(collation="C"), nullable=False),
        sa.Column("disposition", sa.Text(), nullable=False),
        sa.Column("rule_id_class", sa.Text(), nullable=False),
        sa.Column("workbook_rule_id", sa.Text(), nullable=True),
        sa.Column("provision_id", sa.Text(), nullable=True),
        sa.Column("country", sa.Text(), nullable=True),
        sa.Column("sheets_using_rule_id", sa.Text(), nullable=True),
        sa.Column("proposed_action", sa.Text(), nullable=False),
        sa.Column("projection_complete", sa.Boolean(), nullable=False),
        sa.Column("unrepresentable_columns", JSONB(), nullable=False),
        sa.CheckConstraint("kind = 'rule_register'", name="ck_crosswalk_kind"),
        sa.CheckConstraint(f"rule_id_class IN ({CLASSES})", name="ck_crosswalk_class"),
        sa.CheckConstraint(
            "projection_complete = (jsonb_array_length(unrepresentable_columns) = 0)",
            name="ck_crosswalk_projection_flag",
        ),
        sa.CheckConstraint(
            "NOT projection_complete OR (workbook_rule_id IS NOT NULL "
            "AND provision_id IS NOT NULL AND country IS NOT NULL "
            "AND sheets_using_rule_id IS NOT NULL)",
            name="ck_crosswalk_complete_projection",
        ),
        sa.ForeignKeyConstraint(
            ["batch_id", "record_id", "kind", "disposition"],
            [
                f"{S}.import_record.batch_id",
                f"{S}.import_record.record_id",
                f"{S}.import_record.kind",
                f"{S}.import_record.disposition",
            ],
            name="fk_crosswalk_record",
        ),
        schema=S,
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_append_only BEFORE UPDATE OR DELETE ON {S}.{TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {S}.forbid_mutation()"
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_no_truncate BEFORE TRUNCATE ON {S}.{TABLE} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {S}.forbid_mutation()"
    )
    op.execute(f"REVOKE ALL ON {S}.{TABLE} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT ON {S}.{TABLE} TO {RUNTIME}")


def downgrade() -> None:
    if not context.config.attributes.get("allow_data_loss"):
        bind = op.get_bind()
        if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {S}.{TABLE})")).scalar():
            raise RuntimeError(
                f"{S}.{TABLE} holds rows; downgrade would destroy import history. "
                "Use a disposable database, or pass allow_data_loss explicitly."
            )
    op.drop_table(TABLE, schema=S)
