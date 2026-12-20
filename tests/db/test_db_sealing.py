"""M1A-001: committed batches and conflict receipts are sealed by the database.

Uses the real restricted runtime role (``wa_app``) unless stated otherwise.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

from water_alloc.db import migrate
from water_alloc.db.loader import LoadError, load_snapshot
from water_alloc.db.schema import SEALED_TABLES

from db.dbfixtures import derived_synthetic_rules, snapshot, stage
from db.pgharness import PgDatabase
from db.workers import Worker, wait_until
from synthetic import rules_csv, sibling_rows

ACTOR = "sealing-tester"


def _refusal(engine: sa.Engine, sql: str, **params: object) -> tuple[str | None, str]:
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(sql), params)
    except sa_exc.DBAPIError as exc:
        return getattr(exc.orig, "sqlstate", None), str(exc.orig).splitlines()[0]
    return None, ""


@pytest.fixture
def committed(db: PgDatabase, tmp_path: Path) -> tuple[PgDatabase, str]:
    """A committed batch plus a rejected rename with retained artifacts."""
    data = derived_synthetic_rules()
    batch = load_snapshot(db.engine("app"), snapshot(stage(tmp_path, data, out="a")), ACTOR)
    with pytest.raises(LoadError):
        load_snapshot(
            db.engine("app"),
            snapshot(stage(tmp_path, data, out="b", file_name="renamed.csv")),
            ACTOR,
        )
    return db, batch.batch_id


# Statements that would be valid additions to a committed batch without sealing. The first
# two are the reviewer's reproduction (an extra record and an extra issue succeeded before).
LATER_INSERTS = {
    "import_record": (
        "INSERT INTO walloc.import_record SELECT batch_id, gen_random_uuid(), sheet, kind, "
        "source_file_sha256, ordinal + 10000, record_shape, disposition, record_sha256, "
        "content_sha256, byte_start, byte_end, line_start, line_end, artifact_name, "
        "artifact_line + 10000, line_sha256, raw_cells, raw_text, fields, extra, normalized, "
        "legacy_keys, projection_complete, unrepresentable_columns FROM walloc.import_record "
        "WHERE batch_id = :b ORDER BY ordinal LIMIT 1"
    ),
    "import_issue": (
        "INSERT INTO walloc.import_issue SELECT batch_id, record_id, seq + 100, code, severity, "
        "category, field, 'later', projection_complete, unrepresentable_columns "
        "FROM walloc.import_issue WHERE batch_id = :b LIMIT 1"
    ),
    "import_file": (
        "INSERT INTO walloc.import_file SELECT batch_id, sheet || '-later', kind, file_sha256, "
        "file_name, size_bytes, encoding_declared, encoding_used, date_format, bom, "
        "line_endings, has_header, header_profile, file_issues, padding_ordinal_ranges, "
        "physical_records, staged_count, quarantined_count, fragment_count, padding_count, "
        "projection_complete, unrepresentable_columns FROM walloc.import_file "
        "WHERE batch_id = :b LIMIT 1"
    ),
    "import_rejected_input": (
        "INSERT INTO walloc.import_rejected_input (batch_id, sheet, sha256, reason, entry) "
        "VALUES (:b, 'Later', repeat('0', 64), 'later', '{}'::jsonb)"
    ),
    "import_artifact": (
        "INSERT INTO walloc.import_artifact SELECT batch_id, name, sha256, size_bytes, content "
        "FROM walloc.import_artifact WHERE batch_id = :b LIMIT 1"
    ),
    "crosswalk_proposal": (
        "INSERT INTO walloc.crosswalk_proposal SELECT * FROM walloc.crosswalk_proposal "
        "WHERE batch_id = :b LIMIT 1"
    ),
}


def test_sealed_table_list_matches_the_statements() -> None:
    assert set(LATER_INSERTS) | {"import_attempt_artifact"} == set(SEALED_TABLES)


@pytest.mark.parametrize("role", ["app", "owner"])
@pytest.mark.parametrize("table", sorted(LATER_INSERTS))
def test_later_inserts_into_a_committed_batch_are_refused(
    committed: tuple[PgDatabase, str], table: str, role: str
) -> None:
    db, batch = committed
    before = db.counts()
    state, message = _refusal(db.engine(role), LATER_INSERTS[table], b=batch)
    assert state == "23001", message
    assert "is sealed" in message
    assert db.counts() == before


def test_import_file_statement_is_a_valid_row_shape(committed: tuple[PgDatabase, str]) -> None:
    """Guards the import_file probe above: it names every column, so its refusal is the seal."""
    db, _ = committed
    columns = db.scalar(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'walloc' "
        "AND table_name = 'import_file'"
    )
    assert columns == 22


@pytest.mark.parametrize("role", ["app", "owner"])
def test_retained_conflict_artifacts_are_sealed(
    committed: tuple[PgDatabase, str], role: str
) -> None:
    db, _ = committed
    sql = (
        "INSERT INTO walloc.import_attempt_artifact SELECT attempt_id, name, sha256, "
        "size_bytes, content FROM walloc.import_attempt_artifact LIMIT 1"
    )
    state, message = _refusal(db.engine(role), sql)
    assert (state, "is sealed" in message) == ("23001", True), message


def test_only_conflict_attempts_may_keep_artifacts(db: PgDatabase) -> None:
    sql = """
        WITH a AS (
            INSERT INTO walloc.import_attempt (attempt_id, outcome, diagnostics, actor_label,
                actor_authenticated, tool_version, trace_id, error_code)
            VALUES (gen_random_uuid(), 'failed', '{}', 'x', false, 't', gen_random_uuid(), 'x')
            RETURNING attempt_id)
        INSERT INTO walloc.import_attempt_artifact
        SELECT attempt_id, 'manifest.json', encode(sha256('x'), 'hex'), 1, 'x' FROM a
    """
    state, message = _refusal(db.engine("app"), sql)
    assert state == "23514" and "only rejected_conflict" in message


def test_creating_transaction_is_stamped_and_cannot_be_forged(
    committed: tuple[PgDatabase, str],
) -> None:
    db, batch = committed
    with db.engine("app").connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT b.created_txid AS batch_tx, a.created_txid AS attempt_tx "
                "FROM walloc.import_batch b JOIN walloc.import_attempt a "
                "ON a.attempt_id = b.load_attempt_id WHERE b.batch_id = :b"
            ),
            {"b": batch},
        ).one()
    assert row.batch_tx == row.attempt_tx > 0  # batch and its attempt: one transaction
    with db.engine("app").begin() as conn:
        current = conn.execute(sa.text("SELECT pg_current_xact_id()::text::bigint")).scalar_one()
        conn.execute(
            sa.text(
                "INSERT INTO walloc.import_attempt (attempt_id, outcome, diagnostics, "
                "actor_label, actor_authenticated, tool_version, trace_id, error_code, "
                "created_txid) VALUES (gen_random_uuid(), 'failed', '{}', 'x', false, 't', "
                "gen_random_uuid(), 'x', 1)"
            )
        )
        stamped = conn.execute(
            sa.text("SELECT created_txid FROM walloc.import_attempt WHERE error_code = 'x'")
        ).scalar_one()
    assert stamped == current  # the supplied value 1 was overwritten by the trigger


def test_update_delete_and_truncate_protections_remain(committed: tuple[PgDatabase, str]) -> None:
    db, _ = committed
    counts = db.counts()
    for table in SEALED_TABLES:
        assert _refusal(db.engine("app"), f"DELETE FROM walloc.{table}")[0] == "42501"
        if counts[table]:  # row triggers fire only when a row is affected
            assert _refusal(db.engine("owner"), f"DELETE FROM walloc.{table}")[0] == "23001"
        assert _refusal(db.engine("owner"), f"TRUNCATE walloc.{table} CASCADE")[0] == "23001"
    assert (
        _refusal(db.engine("owner"), "UPDATE walloc.import_batch SET created_txid = 1")[0]
        == "23001"
    )


def test_concurrent_sessions_cannot_append_to_an_open_or_committed_batch(
    db: PgDatabase, tmp_path: Path
) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="w")
    batch = snapshot(out).batch_id
    worker = Worker(db, out, tmp_path / "ctl", "before_commit", 0)  # batch written, not committed
    probe = LATER_INSERTS["import_rejected_input"]
    state, message = _refusal(db.engine("app"), probe, b=batch)
    assert state == "23503" and "does not exist in this transaction" in message
    replay: list[str] = []
    waiter = threading.Thread(
        target=lambda: replay.append(load_snapshot(db.engine("app"), snapshot(out), ACTOR).outcome)
    )
    waiter.start()
    wait_until(
        lambda: bool(
            db.cluster.activity(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
            )
        )
    )
    assert worker.release()["outcome"] == "inserted"
    waiter.join(timeout=60)
    assert replay == ["replayed"]
    state, message = _refusal(db.engine("app"), probe, b=batch)
    assert state == "23001" and "is sealed" in message
    assert db.counts()["import_rejected_input"] == 0


def test_exact_replay_still_works(db: PgDatabase, tmp_path: Path) -> None:
    snap = snapshot(stage(tmp_path, derived_synthetic_rules(), out="r"))
    outcomes = [load_snapshot(db.engine("app"), snap, ACTOR).outcome for _ in range(3)]
    assert outcomes == ["inserted", "replayed", "replayed"]
    assert db.counts()["import_record"] == 2


def test_rollback_then_retry_inserts_and_seals(db: PgDatabase, tmp_path: Path) -> None:
    snap = snapshot(stage(tmp_path, rules_csv(sibling_rows()), out="f"))

    def fault(name: str, number: int) -> None:
        if (name, number) == ("records", 1):
            raise RuntimeError("injected fault")

    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), snap, ACTOR, fault=fault)
    assert info.value.outcome == "failed"
    assert db.counts()["import_batch"] == 0
    assert load_snapshot(db.engine("app"), snap, ACTOR).outcome == "inserted"
    assert db.counts()["import_record"] == 682
    state, _ = _refusal(db.engine("app"), LATER_INSERTS["import_record"], b=snap.batch_id)
    assert state == "23001"


def test_upgrade_seals_batches_loaded_before_0004(empty_db: PgDatabase, tmp_path: Path) -> None:
    url = empty_db.url("owner")
    migrate.upgrade(url, "0003_crosswalk_proposal")
    snap = snapshot(stage(tmp_path, derived_synthetic_rules(), out="o"))
    # Insert at 0003 directly (the loader's metadata already knows created_txid, which an
    # INSERT never supplies, so the 0003-era load works unchanged).
    assert load_snapshot(empty_db.engine("app"), snap, ACTOR).outcome == "inserted"
    migrate.upgrade(url)
    migrate.check(url)
    state, message = _refusal(
        empty_db.engine("app"), LATER_INSERTS["import_issue"], b=snap.batch_id
    )
    assert state == "23001" and "is sealed" in message
    assert load_snapshot(empty_db.engine("app"), snap, ACTOR).outcome == "replayed"
    with pytest.raises(RuntimeError, match="removing batch sealing"):
        migrate.downgrade(url, "0003_crosswalk_proposal")
    migrate.downgrade(url, "0003_crosswalk_proposal", allow_data_loss=True)
    assert migrate.current_revision(url) == "0003_crosswalk_proposal"
    migrate.upgrade(url)
    assert migrate.current_revision(url) == "0004_batch_sealing"
