"""Seal committed batches and conflict receipts against later inserts (M1A-001).

Every import_batch and import_attempt row records the transaction that created
it (``created_txid``, stamped by a trigger, so callers cannot choose it). Child
rows of a batch (artifacts, files, rejected inputs, records, issues, crosswalk
proposals) and the preserved artifacts of a rejected-conflict attempt can only
be inserted by that same transaction. Once it commits, the batch or receipt is
sealed: a later INSERT from any session or role (owner included) fails with
SQLSTATE 23001, and an INSERT naming a batch or attempt that does not exist (or
is not visible, e.g. still uncommitted elsewhere) fails with 23503.

Existing rows are stamped with this migration's transaction, so they are sealed
from the moment it commits.

Revision ID: 0004_batch_sealing
Revises: 0003_crosswalk_proposal
Create Date: 2026-12-19

Frozen: never edit a released revision; add a new one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0004_batch_sealing"
down_revision = "0003_crosswalk_proposal"
branch_labels = None
depends_on = None

S = "walloc"
CURRENT = "pg_current_xact_id()::text::bigint"
OWNERS = ("import_batch", "import_attempt")
BATCH_CHILDREN = (
    "import_artifact",
    "import_file",
    "import_rejected_input",
    "import_record",
    "import_issue",
    "crosswalk_proposal",
)


def upgrade() -> None:
    for table in OWNERS:
        # A volatile default rewrites the table without firing row triggers, so the
        # append-only triggers stay in force; the default is dropped straight after.
        op.execute(
            f"ALTER TABLE {S}.{table} ADD COLUMN created_txid bigint NOT NULL DEFAULT ({CURRENT})"
        )
        op.execute(f"ALTER TABLE {S}.{table} ALTER COLUMN created_txid DROP DEFAULT")
        op.execute(
            f"ALTER TABLE {S}.{table} ADD CONSTRAINT ck_{table}_created_txid "
            "CHECK (created_txid > 0)"
        )

    op.execute(
        f"""
        CREATE FUNCTION {S}.stamp_creating_transaction() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            NEW.created_txid := {CURRENT};
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {S}.require_open_batch() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            creator bigint;
        BEGIN
            SELECT b.created_txid INTO creator
            FROM {S}.import_batch b WHERE b.batch_id = NEW.batch_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION '{S}.%: batch % does not exist in this transaction',
                    TG_TABLE_NAME, NEW.batch_id USING ERRCODE = 'foreign_key_violation';
            END IF;
            IF creator <> {CURRENT} THEN
                RAISE EXCEPTION
                    '{S}.%: batch % is sealed; only the transaction that created it may add rows',
                    TG_TABLE_NAME, NEW.batch_id USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION {S}.require_open_conflict_attempt() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            creator bigint;
            attempt_outcome text;
        BEGIN
            SELECT a.created_txid, a.outcome INTO creator, attempt_outcome
            FROM {S}.import_attempt a WHERE a.attempt_id = NEW.attempt_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION '{S}.%: attempt % does not exist in this transaction',
                    TG_TABLE_NAME, NEW.attempt_id USING ERRCODE = 'foreign_key_violation';
            END IF;
            IF attempt_outcome <> 'rejected_conflict' THEN
                RAISE EXCEPTION '{S}.%: only rejected_conflict attempts keep artifacts',
                    TG_TABLE_NAME USING ERRCODE = 'check_violation';
            END IF;
            IF creator <> {CURRENT} THEN
                RAISE EXCEPTION
                    '{S}.%: attempt % is sealed; only the transaction that created it may add rows',
                    TG_TABLE_NAME, NEW.attempt_id USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    for table in OWNERS:
        op.execute(
            f"CREATE TRIGGER {table}_stamp_creator BEFORE INSERT ON {S}.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION {S}.stamp_creating_transaction()"
        )
    for table in BATCH_CHILDREN:
        op.execute(
            f"CREATE TRIGGER {table}_sealed BEFORE INSERT ON {S}.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION {S}.require_open_batch()"
        )
    op.execute(
        f"CREATE TRIGGER import_attempt_artifact_sealed BEFORE INSERT ON "
        f"{S}.import_attempt_artifact FOR EACH ROW "
        f"EXECUTE FUNCTION {S}.require_open_conflict_attempt()"
    )


def downgrade() -> None:
    if not context.config.attributes.get("allow_data_loss"):
        bind = op.get_bind()
        for table in OWNERS:
            if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {S}.{table})")).scalar():
                raise RuntimeError(
                    f"{S}.{table} holds rows; removing batch sealing would leave committed "
                    "history open to later inserts. Use a disposable database, or pass "
                    "allow_data_loss explicitly."
                )
    op.execute(f"DROP TRIGGER import_attempt_artifact_sealed ON {S}.import_attempt_artifact")
    for table in BATCH_CHILDREN:
        op.execute(f"DROP TRIGGER {table}_sealed ON {S}.{table}")
    for table in OWNERS:
        op.execute(f"DROP TRIGGER {table}_stamp_creator ON {S}.{table}")
    op.execute(f"DROP FUNCTION {S}.require_open_conflict_attempt()")
    op.execute(f"DROP FUNCTION {S}.require_open_batch()")
    op.execute(f"DROP FUNCTION {S}.stamp_creating_transaction()")
    for table in OWNERS:
        op.execute(f"ALTER TABLE {S}.{table} DROP COLUMN created_txid")
