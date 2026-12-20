"""Scenario 1 (migrations, drift, downgrade guard), 13 (roles), 14 (constraints)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

from water_alloc.contracts.model import Kind
from water_alloc.db import migrate
from water_alloc.db.loader import LoadError, _Context, _insert_attempt, _insert_batch, load_snapshot
from water_alloc.db.plan import build_load_plan
from water_alloc.db.schema import APPEND_ONLY_TABLES, SEALED_TABLES

from db.dbfixtures import derived_synthetic_rules, snapshot, stage
from db.pgharness import HarnessRefusedError, PgCluster, PgDatabase

HEAD = "0004_batch_sealing"


def test_upgrade_downgrade_upgrade_and_no_drift(empty_db: PgDatabase) -> None:
    url = empty_db.url("owner")
    assert migrate.current_revision(url) is None
    migrate.upgrade(url)
    assert migrate.current_revision(url) == HEAD
    migrate.check(url)
    for step in ("0003_crosswalk_proposal", "0002_import_core", "0001_attempts_audit", "base"):
        migrate.downgrade(url, step)
        assert migrate.current_revision(url) == (None if step == "base" else step)
    tables = empty_db.scalar(
        "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'walloc' "
        "AND table_name <> 'alembic_version'"
    )
    assert tables == 0
    migrate.upgrade(url, "0001_attempts_audit")
    migrate.upgrade(url)
    assert migrate.current_revision(url) == HEAD
    migrate.check(url)


def test_downgrade_refuses_to_destroy_loaded_history(empty_db: PgDatabase, tmp_path: Path) -> None:
    url = empty_db.url("owner")
    migrate.upgrade(url)
    load_snapshot(
        empty_db.engine("app"), snapshot(stage(tmp_path, derived_synthetic_rules(), out="a")), "t"
    )
    with pytest.raises(RuntimeError, match="holds rows"):
        migrate.downgrade(url, "base")
    assert migrate.current_revision(url) == HEAD
    assert empty_db.counts()["import_record"] == 2
    migrate.downgrade(url, "base", allow_data_loss=True)
    assert migrate.current_revision(url) is None


def test_schema_uses_c_collation_utf8_and_named_checks(db: PgDatabase) -> None:
    assert db.scalar("SELECT current_setting('server_encoding')") == "UTF8"
    collation = db.scalar(
        "SELECT collation_name FROM information_schema.columns WHERE table_schema = 'walloc' "
        "AND table_name = 'import_record' AND column_name = 'sheet'"
    )
    assert collation == "C"
    checks = db.scalar(
        "SELECT count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
        "WHERE n.nspname = 'walloc' AND c.contype = 'c'"
    )
    assert isinstance(checks, int) and checks >= 50
    triggers = db.scalar(
        "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'walloc' "
        "AND NOT t.tgisinternal"
    )
    # append-only (2 per table) + sealing (1 per sealed table) + creator stamps (2)
    assert triggers == 2 * len(APPEND_ONLY_TABLES) + len(SEALED_TABLES) + 2


# --- scenario 13: roles and immutability -----------------------------------------------------
@pytest.fixture
def loaded(db: PgDatabase, tmp_path: Path) -> PgDatabase:
    """Every walloc table holds at least one row (a load plus a rejected rename)."""
    data = derived_synthetic_rules()
    duplicate = [(Kind.RULE_REGISTER, "R2", "duplicate.csv", data)]
    load_snapshot(db.engine("app"), snapshot(stage(tmp_path, data, out="a", extra=duplicate)), "t")
    renamed = snapshot(stage(tmp_path, data, out="b", file_name="renamed.csv"))
    with pytest.raises(LoadError):
        load_snapshot(db.engine("app"), renamed, "t")
    assert all(count > 0 for count in db.counts().values()), db.counts()
    return db


def _sqlstate(engine: sa.Engine, sql: str) -> str | None:
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(sql))
    except sa_exc.DBAPIError as exc:
        return getattr(exc.orig, "sqlstate", None)
    return None


@pytest.mark.parametrize("table", APPEND_ONLY_TABLES)
def test_runtime_role_can_only_read_and_append(loaded: PgDatabase, table: str) -> None:
    app = loaded.engine("app")
    assert _sqlstate(app, f"SELECT count(*) FROM walloc.{table}") is None
    for sql in (
        f"UPDATE walloc.{table} SET {_any_column(table)} = {_any_column(table)}",
        f"DELETE FROM walloc.{table}",
        f"TRUNCATE walloc.{table}",
        f"DROP TABLE walloc.{table}",
        f"ALTER TABLE walloc.{table} ADD COLUMN x int",
    ):
        assert _sqlstate(app, sql) == "42501", sql  # insufficient_privilege


@pytest.mark.parametrize("table", APPEND_ONLY_TABLES)
def test_even_the_owner_cannot_rewrite_history(loaded: PgDatabase, table: str) -> None:
    owner = loaded.engine("owner")
    column = _any_column(table)
    assert _sqlstate(owner, f"UPDATE walloc.{table} SET {column} = {column}") == "23001"
    assert _sqlstate(owner, f"DELETE FROM walloc.{table}") == "23001"
    assert _sqlstate(owner, f"TRUNCATE walloc.{table} CASCADE") == "23001"
    assert loaded.counts()["import_batch"] == 1


def test_runtime_role_cannot_create_objects(loaded: PgDatabase) -> None:
    app = loaded.engine("app")
    assert _sqlstate(app, "CREATE TABLE walloc.shadow (x int)") == "42501"
    assert _sqlstate(app, "CREATE SCHEMA rogue") == "42501"


def test_test_admin_cannot_reach_development_database(pg: PgCluster) -> None:
    with pytest.raises(HarnessRefusedError):
        pg.drop_database("wa_dev")
    engine = sa.create_engine(pg.url("admin", "wa_dev"), poolclass=sa.pool.NullPool)
    try:
        with pytest.raises(sa_exc.OperationalError, match="permission denied"), engine.connect():
            pass
    finally:
        engine.dispose()


def _any_column(table: str) -> str:
    return {
        "import_attempt": "outcome",
        "import_attempt_artifact": "name",
        "audit_event": "action",
        "import_batch": "tool_version",
        "import_artifact": "name",
        "import_file": "file_name",
        "import_rejected_input": "reason",
        "import_record": "disposition",
        "import_issue": "detail",
        "crosswalk_proposal": "proposed_action",
    }[table]


# --- scenario 14: constraints reject impossible rows -------------------------------------------
# Since migration 0004 a committed batch is sealed: any later child INSERT fails with 23001
# before CHECK, unique and foreign-key checks run (tests/db/test_db_sealing.py). Child-row
# constraints are therefore exercised inside the transaction that creates the batch, where
# they are the only line of defence. Each statement runs in its own savepoint.
SqlState = Callable[[str], "str | None"]


@pytest.fixture
def open_batch(db: PgDatabase, tmp_path: Path) -> Iterator[SqlState]:
    plan = build_load_plan(snapshot(stage(tmp_path, derived_synthetic_rules(), out="open")))
    conn = db.engine("owner").connect()
    tx = conn.begin()
    ctx = _Context("constraint-tester", None)
    _insert_attempt(conn, ctx, "inserted", batch_id=plan.batch_id, fingerprint=plan.fingerprint)
    _insert_batch(conn, plan, ctx, None)

    def sqlstate(sql: str) -> str | None:
        savepoint = conn.begin_nested()
        try:
            conn.execute(sa.text(sql))
        except sa_exc.DBAPIError as exc:
            savepoint.rollback()
            return getattr(exc.orig, "sqlstate", None)
        savepoint.rollback()
        return None

    try:
        yield sqlstate
    finally:
        tx.rollback()
        conn.close()


def _batch(db: PgDatabase) -> str:
    return str(db.scalar("SELECT batch_id FROM walloc.import_batch"))


def _copy_record(overrides: str, where: str = "") -> str:
    columns = (
        "batch_id, record_id, sheet, kind, source_file_sha256, ordinal, record_shape, "
        "disposition, record_sha256, content_sha256, byte_start, byte_end, line_start, "
        "line_end, artifact_name, artifact_line, line_sha256, raw_cells, raw_text, fields, "
        "extra, normalized, legacy_keys, projection_complete, unrepresentable_columns"
    )
    selected = columns
    for item in overrides.split(";"):
        name, value = item.split("=", 1)
        selected = selected.replace(name.strip(), value.strip(), 1)
    return (
        f"INSERT INTO walloc.import_record ({columns}) SELECT {selected} "
        f"FROM walloc.import_record {where} LIMIT 1"
    )


@pytest.mark.parametrize(
    ("overrides", "sqlstate"),
    [
        ("kind='search_log'; record_id=gen_random_uuid(); ordinal=50", "23503"),
        ("source_file_sha256=repeat('0', 64); record_id=gen_random_uuid(); ordinal=51", "23503"),
        ("record_shape='fragment'; record_id=gen_random_uuid(); ordinal=52", "23514"),
        ("disposition='padding'; record_id=gen_random_uuid(); ordinal=53", "23514"),
        ("record_id=gen_random_uuid()", "23505"),  # same (batch, sheet, ordinal)
        ("ordinal=54", "23505"),  # same (batch, record_id)
        ("projection_complete=false; record_id=gen_random_uuid(); ordinal=55", "23514"),
    ],
)
def test_record_constraints(open_batch: SqlState, overrides: str, sqlstate: str) -> None:
    sql = _copy_record(overrides, "WHERE disposition = 'staged'")
    assert open_batch(sql) == sqlstate


@pytest.mark.parametrize(
    ("sql", "sqlstate"),
    [
        (
            "INSERT INTO walloc.import_issue SELECT batch_id, record_id, 99, code, 'fatal', "
            "category, field, detail, projection_complete, unrepresentable_columns "
            "FROM walloc.import_issue LIMIT 1",
            "23514",
        ),
        (
            "INSERT INTO walloc.import_issue SELECT batch_id, gen_random_uuid(), 0, code, "
            "severity, category, field, detail, projection_complete, unrepresentable_columns "
            "FROM walloc.import_issue LIMIT 1",
            "23503",
        ),
        (
            "INSERT INTO walloc.import_artifact SELECT batch_id, 'extra.bin', sha256, "
            "size_bytes, content FROM walloc.import_artifact LIMIT 1",
            "23514",
        ),
        (
            # CHECK runs before the unique index, so a wrong digest is caught as such.
            "INSERT INTO walloc.import_artifact SELECT batch_id, name, repeat('0', 64), "
            "size_bytes, content FROM walloc.import_artifact LIMIT 1",
            "23514",
        ),
        (
            "INSERT INTO walloc.crosswalk_proposal SELECT batch_id, record_id, "
            "'historical_source_log', disposition, rule_id_class, workbook_rule_id, "
            "provision_id, country, sheets_using_rule_id, proposed_action, "
            "projection_complete, unrepresentable_columns FROM walloc.crosswalk_proposal LIMIT 1",
            "23514",
        ),
        (
            "INSERT INTO walloc.import_rejected_input (batch_id, sheet) "
            "SELECT gen_random_uuid(), 'x' FROM walloc.import_batch LIMIT 1",
            "23503",  # child of a batch that does not exist
        ),
    ],
    ids=[
        "bad-severity",
        "issue-without-record",
        "unknown-artifact",
        "artifact-digest-mismatch",
        "crosswalk-on-historical",
        "child-of-missing-batch",
    ],
)
def test_child_constraints(open_batch: SqlState, sql: str, sqlstate: str) -> None:
    assert open_batch(sql) == sqlstate


@pytest.mark.parametrize(
    ("sql", "sqlstate"),
    [
        (
            "INSERT INTO walloc.import_attempt (attempt_id, outcome, claimed_batch_id, "
            "artifact_fingerprint, diagnostics, actor_label, actor_authenticated, tool_version, "
            "trace_id) SELECT gen_random_uuid(), 'inserted', batch_id, artifact_fingerprint, "
            "'{}', 'x', false, 't', gen_random_uuid() FROM walloc.import_batch",
            "23505",  # a second 'inserted' attempt for the same batch
        ),
        (
            "INSERT INTO walloc.import_attempt (attempt_id, outcome, diagnostics, actor_label, "
            "actor_authenticated, tool_version, trace_id, error_code) VALUES "
            "(gen_random_uuid(), 'failed', '{}', '   ', false, 't', gen_random_uuid(), 'x')",
            "23514",  # blank actor
        ),
        (
            "INSERT INTO walloc.import_attempt (attempt_id, outcome, diagnostics, actor_label, "
            "actor_authenticated, tool_version, trace_id, error_code) VALUES "
            "(gen_random_uuid(), 'failed', '{}', 'x', true, 't', gen_random_uuid(), 'x')",
            "23514",  # authenticated actors do not exist in M1a
        ),
    ],
    ids=["second-insert-attempt", "blank-actor", "authenticated-actor"],
)
def test_attempt_constraints(loaded: PgDatabase, sql: str, sqlstate: str) -> None:
    assert _sqlstate(loaded.engine("owner"), sql) == sqlstate


def test_batch_must_reference_its_own_inserting_attempt(loaded: PgDatabase) -> None:
    batch = _batch(loaded)
    sql = (
        "INSERT INTO walloc.import_batch SELECT gen_random_uuid(), artifact_fingerprint, "
        "manifest_sha256, contract_version, contract_sha256, tool_version, mode, files_count, "
        "staged_count, quarantined_count, empty_padding_count, manifest, "
        "manifest_projection_complete, load_attempt_id, load_outcome, loaded_at "
        f"FROM walloc.import_batch WHERE batch_id = '{batch}'"
    )
    assert _sqlstate(loaded.engine("owner"), sql) in {"23503", "23505"}
