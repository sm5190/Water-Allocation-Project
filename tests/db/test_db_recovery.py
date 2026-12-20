"""M1A-004 (conflict retention is reported truthfully) and M1A-006 (verified commit
recovery at READ COMMITTED), against real PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from water_alloc.cli import main as walloc
from water_alloc.db.loader import (
    LoadError,
    OutcomeUnknownError,
    _Context,
    _prepare,
    _resolve_after_commit_error,
    load_snapshot,
)
from water_alloc.db.plan import build_load_plan
from water_alloc.db.settings import DatabaseConfigError, make_engine
from water_alloc.legacy_import.integrity import VerifiedStaging

from db.dbfixtures import derived_synthetic_rules, snapshot, stage
from db.pgharness import PgDatabase
from db.tcpproxy import Proxy

ACTOR = "recovery-tester"


def _pair(tmp_path: Path) -> tuple[VerifiedStaging, VerifiedStaging]:
    data = derived_synthetic_rules()
    original = snapshot(stage(tmp_path, data, out="orig"))
    renamed = snapshot(stage(tmp_path, data, out="ren", file_name="renamed.csv"))
    return original, renamed


def _retained(db: PgDatabase, attempt_id: str) -> dict[str, str]:
    with db.engine("owner").connect() as conn:
        return {
            r.name: r.digest
            for r in conn.execute(
                sa.text(
                    "SELECT name, encode(sha256(content), 'hex') AS digest "
                    "FROM walloc.import_attempt_artifact WHERE attempt_id = :a"
                ),
                {"a": attempt_id},
            )
        }


def _attempt(db: PgDatabase, attempt_id: str) -> dict[str, Any] | None:
    with db.engine("owner").connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT outcome, error_code, conflict_class, diagnostics "
                "FROM walloc.import_attempt WHERE attempt_id = :a"
            ),
            {"a": attempt_id},
        ).first()
    return None if row is None else dict(row._mapping)


def _expected_digests(snap: VerifiedStaging) -> dict[str, str]:
    return {r["name"]: r["sha256"] for r in build_load_plan(snap).artifact_rows}


def _original_intact(db: PgDatabase, original: VerifiedStaging) -> None:
    with db.engine("owner").connect() as conn:
        fingerprint = conn.execute(
            sa.text("SELECT artifact_fingerprint FROM walloc.import_batch WHERE batch_id = :b"),
            {"b": original.batch_id},
        ).scalar_one()
        stored = {
            r.name: bytes(r.content)
            for r in conn.execute(
                sa.text("SELECT name, content FROM walloc.import_artifact WHERE batch_id = :b"),
                {"b": original.batch_id},
            )
        }
    assert fingerprint == original.fingerprint
    assert stored == dict(original.artifacts)


# --- M1A-004: retention succeeds ---------------------------------------------------------------
def test_successful_retention_is_confirmed_and_complete(db: PgDatabase, tmp_path: Path) -> None:
    original, renamed = _pair(tmp_path)
    load_snapshot(db.engine("app"), original, ACTOR)
    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), renamed, ACTOR)
    error = info.value
    assert (error.outcome, error.code, error.recorded) == (
        "rejected_conflict",
        "artifact_fingerprint_conflict",
        True,
    )
    assert "are retained with attempt" in str(error)
    assert _retained(db, error.attempt_id) == _expected_digests(renamed)
    _original_intact(db, original)


# --- M1A-004: confirmed retention failure -------------------------------------------------------
@pytest.fixture
def failing_retention(db: PgDatabase) -> Iterator[None]:
    """A test-only trigger in this disposable database makes every INSERT into
    import_attempt_artifact fail, reproducing the reviewer's scenario."""
    with db.engine("owner").begin() as conn:
        conn.execute(
            sa.text(
                "CREATE FUNCTION walloc.test_refuse_retention() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected retention failure'; END $$"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TRIGGER zz_test_refuse_retention BEFORE INSERT ON "
                "walloc.import_attempt_artifact FOR EACH ROW "
                "EXECUTE FUNCTION walloc.test_refuse_retention()"
            )
        )
    yield
    with db.engine("owner").begin() as conn:
        conn.execute(
            sa.text("DROP TRIGGER zz_test_refuse_retention ON walloc.import_attempt_artifact")
        )
        conn.execute(sa.text("DROP FUNCTION walloc.test_refuse_retention()"))


def _assert_confirmed_failure(db: PgDatabase, error: LoadError, original: VerifiedStaging) -> None:
    assert (error.outcome, error.code, error.recorded) == (
        "failed",
        "conflict_retention_failed",
        True,
    )
    message = str(error)
    assert "NOT retained" in message and "are retained" not in message
    assert "Rerun the same load" in message
    assert _retained(db, error.attempt_id) == {}
    attempt = _attempt(db, error.attempt_id)
    assert attempt is not None and attempt["outcome"] == "failed"
    assert attempt["error_code"] == "conflict_retention_failed"
    assert attempt["conflict_class"] is None  # only rejected_conflict receipts carry a class
    assert attempt["diagnostics"]["artifacts_retained"] is False
    assert attempt["diagnostics"]["conflict_class"] == "provenance_only"
    assert db.scalar("SELECT count(*) FROM walloc.import_attempt_artifact") == 0
    _original_intact(db, original)


def test_reviewer_reproduction_retention_insert_failure(
    db: PgDatabase, tmp_path: Path, failing_retention: None
) -> None:
    original, renamed = _pair(tmp_path)
    load_snapshot(db.engine("app"), original, ACTOR)
    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), renamed, ACTOR)
    _assert_confirmed_failure(db, info.value, original)


def test_cli_reports_retention_failure_as_operational_failure(
    db: PgDatabase,
    tmp_path: Path,
    failing_retention: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = derived_synthetic_rules()
    original = stage(tmp_path, data, out="orig")
    renamed = stage(tmp_path, data, out="ren", file_name="renamed.csv")
    monkeypatch.setenv("WA_DATABASE_URL", db.url("app").render_as_string(hide_password=False))
    assert walloc(["db", "load", "--staging", str(original), "--actor", ACTOR]) == 0
    capsys.readouterr()
    assert walloc(["db", "load", "--staging", str(renamed), "--actor", ACTOR]) == 2
    out = capsys.readouterr().out
    assert '"outcome": "failed"' in out and '"error_code": "conflict_retention_failed"' in out


@pytest.mark.parametrize("point", ["conflict_artifacts", "conflict_before_commit"])
def test_failure_before_retention_commit_is_confirmed(
    db: PgDatabase, tmp_path: Path, point: str
) -> None:
    original, renamed = _pair(tmp_path)
    load_snapshot(db.engine("app"), original, ACTOR)

    def fault(name: str, _number: int) -> None:
        if name == point:
            raise RuntimeError("injected fault")

    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), renamed, ACTOR, fault=fault)
    _assert_confirmed_failure(db, info.value, original)
    # Retrying keeps the evidence.
    with pytest.raises(LoadError) as again:
        load_snapshot(db.engine("app"), renamed, ACTOR)
    assert again.value.outcome == "rejected_conflict"
    assert _retained(db, again.value.attempt_id) == _expected_digests(renamed)


# --- M1A-004: uncertain retention outcomes -------------------------------------------------------
def _through(db: PgDatabase, proxy: Proxy, options: str | None = None) -> sa.Engine:
    port = proxy.start()
    query = {"sslmode": "disable"} | ({"options": options} if options else {})
    return make_engine(
        db.url("app").set(host="127.0.0.1", port=port, query=query), "walloc-test-proxied"
    )


def _proxy(db: PgDatabase, mode: str, refuse_after: bool = False) -> Proxy:
    url = db.url("app")
    return Proxy(str(url.host), int(url.port or 5432), mode=mode, refuse_after=refuse_after)


def test_lost_retention_ack_is_confirmed_after_reconnect(db: PgDatabase, tmp_path: Path) -> None:
    original, renamed = _pair(tmp_path)
    load_snapshot(db.engine("app"), original, ACTOR)
    proxy = _proxy(db, "drop_after_commit")
    engine = _through(db, proxy)
    try:
        with pytest.raises(LoadError) as info:
            load_snapshot(engine, renamed, ACTOR, recovery_engine=db.engine("app"))
    finally:
        proxy.stop()
        engine.dispose()
    assert proxy.server_committed.is_set()
    error = info.value
    assert (error.outcome, error.recorded) == ("rejected_conflict", True)
    assert "confirmed after reconnecting" in str(error)
    assert _retained(db, error.attempt_id) == _expected_digests(renamed)
    assert db.scalar("SELECT count(*) FROM walloc.import_attempt WHERE outcome = 'failed'") == 0
    assert (
        db.scalar(
            "SELECT count(*) FROM walloc.audit_event WHERE action = 'import.outcome_confirmed'"
        )
        == 1
    )


def test_unreachable_after_lost_retention_ack_is_unknown(db: PgDatabase, tmp_path: Path) -> None:
    original, renamed = _pair(tmp_path)
    load_snapshot(db.engine("app"), original, ACTOR)
    proxy = _proxy(db, "drop_after_commit", refuse_after=True)
    engine = _through(db, proxy)
    try:
        with pytest.raises(OutcomeUnknownError) as info:
            load_snapshot(engine, renamed, ACTOR)  # recovery goes through the dead proxy too
    finally:
        proxy.stop()
        engine.dispose()
    unknown = info.value
    assert unknown.code == "conflict_retention_unknown"
    message = str(unknown)
    assert "is unknown" in message and f"walloc db attempt {unknown.attempt_id}" in message
    assert unknown.to_json()["outcome"] == "outcome_unknown"
    # It did commit; nothing contradicts that.
    assert _retained(db, unknown.attempt_id) == _expected_digests(renamed)
    assert db.scalar("SELECT count(*) FROM walloc.import_attempt WHERE outcome = 'failed'") == 0
    _original_intact(db, original)


def test_retention_abort_before_commit_reaches_server_is_confirmed(
    db: PgDatabase, tmp_path: Path
) -> None:
    original, renamed = _pair(tmp_path)
    load_snapshot(db.engine("app"), original, ACTOR)
    proxy = _proxy(db, "drop_before_commit")
    engine = _through(db, proxy)
    try:
        with pytest.raises(LoadError) as info:
            load_snapshot(engine, renamed, ACTOR, recovery_engine=db.engine("app"))
    finally:
        proxy.stop()
        engine.dispose()
    assert proxy.triggered.is_set() and not proxy.server_committed.is_set()
    error = info.value
    assert (error.outcome, error.code, error.recorded) == (
        "failed",
        "conflict_retention_failed",
        True,
    )
    assert "confirmed absent" in str(error)
    assert _retained(db, error.attempt_id) == {}
    attempt = _attempt(db, error.attempt_id)
    assert attempt is not None
    assert attempt["diagnostics"]["confirmed_absent_after_reconnect"] is True
    _original_intact(db, original)


# --- M1A-006: READ COMMITTED is enforced ------------------------------------------------------
SERIALIZABLE = "-c default_transaction_isolation=serializable"


def test_loads_run_read_committed_under_a_serializable_default(
    db: PgDatabase, tmp_path: Path
) -> None:
    url = db.url("app").update_query_dict({"options": SERIALIZABLE})
    engine = make_engine(url, "walloc-test-serializable")
    try:
        with engine.connect() as conn:
            default = conn.execute(sa.text("SHOW transaction_isolation")).scalar_one()
            assert default == "serializable"
            conn.rollback()
            with pytest.raises(DatabaseConfigError, match="read committed"):
                _prepare(conn, 1000)  # the check refuses a non-READ COMMITTED transaction
        original, renamed = _pair(tmp_path)
        assert load_snapshot(engine, original, ACTOR).outcome == "inserted"
        assert load_snapshot(engine, original, ACTOR).outcome == "replayed"
        with pytest.raises(LoadError) as info:
            load_snapshot(engine, renamed, ACTOR)
        assert info.value.outcome == "rejected_conflict"
    finally:
        engine.dispose()


def test_recovery_runs_read_committed_under_a_serializable_default(
    db: PgDatabase, tmp_path: Path
) -> None:
    proxy = _proxy(db, "drop_after_commit")
    engine = _through(db, proxy, SERIALIZABLE)
    recovery = make_engine(
        db.url("app").update_query_dict({"options": SERIALIZABLE}), "walloc-test-recovery"
    )
    try:
        result = load_snapshot(
            engine, _pair(tmp_path)[0], ACTOR, recovery_engine=recovery, lock_timeout_ms=5000
        )
    finally:
        proxy.stop()
        engine.dispose()
        recovery.dispose()
    assert (result.outcome, result.confirmed_after_reconnect) == ("inserted", True)


# --- M1A-006: recovered metadata must match -----------------------------------------------------
@pytest.mark.parametrize(
    ("whose_attempt", "expected", "problem"),
    [
        ("other_batch", "inserted", "a different batch ID"),
        ("conflict", "inserted", "outcome rejected_conflict instead of inserted"),
        ("own", "replayed", "outcome inserted instead of replayed"),
    ],
)
def test_mismatched_recovery_metadata_is_never_confirmed(
    db: PgDatabase, tmp_path: Path, whose_attempt: str, expected: str, problem: str
) -> None:
    original, renamed = _pair(tmp_path)
    other = snapshot(stage(tmp_path, derived_synthetic_rules("2026-01-02"), out="other"))
    app = db.engine("app")
    inserted = load_snapshot(app, original, ACTOR)
    other_insert = load_snapshot(app, other, ACTOR)
    with pytest.raises(LoadError) as conflict:
        load_snapshot(app, renamed, ACTOR)
    attempt_id = {
        "other_batch": other_insert.attempt_id,
        "conflict": conflict.value.attempt_id,
        "own": inserted.attempt_id,
    }[whose_attempt]
    before = db.counts()
    ctx = _Context(ACTOR, None, attempt_id=attempt_id)
    with pytest.raises(OutcomeUnknownError) as info:
        _resolve_after_commit_error(
            app, ctx, build_load_plan(original), expected, 5000, RuntimeError("lost ack")
        )
    assert info.value.code == "recovery_mismatch"
    assert problem in str(info.value)
    assert db.counts() == before  # nothing confirmed, audited or recorded
