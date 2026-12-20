"""Concurrency and transaction recovery against real PostgreSQL.

Proposal scenarios 8-12 and brief acceptance case 5 (lost acknowledgement after
COMMIT, confirmed precommit abort, unreachable database).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from water_alloc.db.loader import (
    LoadError,
    LoadResult,
    OutcomeUnknownError,
    find_attempt,
    load_snapshot,
)
from water_alloc.db.settings import make_engine
from water_alloc.legacy_import.integrity import VerifiedStaging

from db.dbfixtures import derived_synthetic_rules, snapshot, stage
from db.pgharness import PgDatabase
from db.tcpproxy import Proxy
from synthetic import rule_row, rules_csv, sibling_rows

ACTOR = "concurrency-tester"
WORKER = Path(__file__).with_name("load_worker.py")
BATCH_TABLES = (
    "import_batch",
    "import_artifact",
    "import_file",
    "import_record",
    "import_issue",
    "crosswalk_proposal",
)


def _outcome(fn: Callable[[], LoadResult]) -> str:
    try:
        return fn().outcome
    except LoadError as exc:
        return exc.outcome


def _race(*calls: Callable[[], LoadResult]) -> list[str]:
    barrier = threading.Barrier(len(calls))
    results: list[str] = ["?"] * len(calls)

    def run(index: int) -> None:
        barrier.wait()
        results[index] = _outcome(calls[index])

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    return sorted(results)


def _assert_no_batch_rows(db: PgDatabase) -> None:
    counts = db.counts()
    assert {t: counts[t] for t in BATCH_TABLES} == dict.fromkeys(BATCH_TABLES, 0)


# --- scenario 8: same batch, concurrently ------------------------------------------------------
def test_concurrent_loads_of_one_batch_commit_exactly_once(db: PgDatabase, tmp_path: Path) -> None:
    iterations = 20
    for i in range(iterations):
        snap = snapshot(
            stage(tmp_path, rules_csv([rule_row(**{"Rule ID": str(i + 1)})]), out=f"c{i}")
        )
        a, b = db.engine("app"), db.engine("app")
        assert _race(
            lambda e=a, s=snap: load_snapshot(e, s, ACTOR),
            lambda e=b, s=snap: load_snapshot(e, s, ACTOR),
        ) == [
            "inserted",
            "replayed",
        ]
    counts = db.counts()
    assert counts["import_batch"] == iterations
    assert counts["import_record"] == iterations
    assert counts["import_attempt"] == 2 * iterations
    duplicates = db.scalar(
        "SELECT count(*) FROM (SELECT batch_id, record_id FROM walloc.import_record "
        "GROUP BY 1, 2 HAVING count(*) > 1) d"
    )
    assert duplicates == 0


class _Worker:
    """A loader subprocess paused at a fault stage."""

    def __init__(
        self, db: PgDatabase, staging: Path, control: Path, stage: str, index: int
    ) -> None:
        control.mkdir(parents=True, exist_ok=True)
        self.control = control
        env = dict(os.environ)
        env["WA_TEST_WORKER_URL"] = db.url("app").render_as_string(hide_password=False)
        src = Path(__file__).resolve().parents[2] / "src"
        env["PYTHONPATH"] = os.pathsep.join([str(src), env.get("PYTHONPATH", "")])
        self.process = subprocess.Popen(
            [sys.executable, str(WORKER), str(staging), stage, str(index), str(control)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 60
        while not (control / "ready").exists():
            if self.process.poll() is not None:
                raise AssertionError(
                    self.process.stderr.read().decode() if self.process.stderr else ""
                )
            if time.monotonic() > deadline:
                self.process.kill()
                raise AssertionError("worker never reached its pause point")
            time.sleep(0.05)
        self.backend_pid = int((control / "ready").read_text(encoding="utf-8"))

    def release(self) -> dict[str, Any]:
        (self.control / "continue").write_text("go", encoding="utf-8")
        self.process.wait(timeout=60)
        return json.loads((self.control / "result.json").read_text(encoding="utf-8"))


def _wait_until(predicate: Callable[[], bool], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.05)


def test_second_loader_waits_on_the_batch_lock_then_replays(db: PgDatabase, tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="w")
    worker = _Worker(db, out, tmp_path / "ctl", "locked", 0)
    results: list[str] = []
    waiter = make_engine(db.url("app"), "walloc-test-waiter")
    thread = threading.Thread(
        target=lambda: results.append(_outcome(lambda: load_snapshot(waiter, snapshot(out), ACTOR)))
    )
    thread.start()

    def waiting_on_advisory() -> bool:
        return bool(
            db.cluster.activity(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name = "
                "'walloc-test-waiter' AND wait_event_type = 'Lock' AND wait_event = 'advisory'"
            )
        )

    _wait_until(waiting_on_advisory)
    assert db.counts()["import_batch"] == 0
    first = worker.release()
    thread.join(timeout=60)
    waiter.dispose()
    assert (first["outcome"], results) == ("inserted", ["replayed"])
    assert db.counts()["import_batch"] == 1


def test_lock_wait_is_bounded(db: PgDatabase, tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="lt")
    worker = _Worker(db, out, tmp_path / "ctl", "locked", 0)
    try:
        started = time.monotonic()
        with pytest.raises(LoadError) as info:
            load_snapshot(db.engine("app"), snapshot(out), ACTOR, lock_timeout_ms=300)
        assert time.monotonic() - started < 10
        assert (info.value.outcome, info.value.code, info.value.recorded) == (
            "failed",
            "lock_timeout",
            True,
        )
    finally:
        assert worker.release()["outcome"] == "inserted"


# --- scenario 9: conflicting variants, concurrently -----------------------------------------------
def test_concurrent_conflicting_variants_commit_one_and_keep_the_other(
    db: PgDatabase, tmp_path: Path
) -> None:
    for i in range(10):
        data = rules_csv([rule_row(**{"Rule ID": str(100 + i)})])
        original = snapshot(stage(tmp_path, data, out=f"o{i}"))
        renamed = snapshot(stage(tmp_path, data, out=f"r{i}", file_name="renamed.csv"))
        a, b = db.engine("app"), db.engine("app")
        outcomes = _race(
            lambda e=a, s=original: load_snapshot(e, s, ACTOR),
            lambda e=b, s=renamed: load_snapshot(e, s, ACTOR),
        )
        assert outcomes == ["inserted", "rejected_conflict"]
    counts = db.counts()
    assert counts["import_batch"] == 10
    assert counts["import_attempt_artifact"] == 10 * 6


# --- scenario 10: failure at every stage leaves nothing ----------------------------------------
@pytest.mark.parametrize(
    ("stage_name", "index"),
    [("locked", 0), ("records", 0), ("records", 1), ("before_commit", 0)],
)
def test_injected_failure_leaves_zero_partial_rows(
    db: PgDatabase, tmp_path: Path, stage_name: str, index: int
) -> None:
    snap = snapshot(stage(tmp_path, rules_csv(sibling_rows()), out="f"))  # 682 rows: 2 chunks

    def fault(name: str, number: int) -> None:
        if (name, number) == (stage_name, index):
            raise RuntimeError("injected fault")

    with pytest.raises(LoadError) as info:
        load_snapshot(db.engine("app"), snap, ACTOR, fault=fault)
    error = info.value
    assert (error.outcome, error.code, error.recorded) == ("failed", "unexpected_error", True)
    _assert_no_batch_rows(db)
    attempt = find_attempt(db.engine("app"), error.attempt_id)
    assert attempt is not None and attempt["outcome"] == "failed"
    assert db.scalar("SELECT count(*) FROM walloc.audit_event WHERE action = 'import.failed'") == 1
    assert load_snapshot(db.engine("app"), snap, ACTOR).outcome == "inserted"


# --- scenario 11: the loader process is killed halfway --------------------------------------------
def test_killed_loader_process_leaves_zero_rows_and_rerun_inserts(
    db: PgDatabase, tmp_path: Path
) -> None:
    out = stage(tmp_path, rules_csv(sibling_rows()), out="k")
    worker = _Worker(db, out, tmp_path / "ctl", "records", 0)  # 500 of 682 rows inserted
    in_flight = db.cluster.activity(
        "SELECT state FROM pg_stat_activity WHERE pid = :pid", pid=worker.backend_pid
    )
    assert in_flight == "idle in transaction"
    assert db.counts()["import_record"] == 0  # uncommitted rows are invisible
    worker.process.kill()
    worker.process.wait(timeout=30)
    _wait_until(
        lambda: (
            not db.cluster.activity(
                "SELECT count(*) FROM pg_stat_activity WHERE pid = :pid", pid=worker.backend_pid
            )
        )
    )
    _assert_no_batch_rows(db)
    assert db.counts()["import_attempt"] == 0  # a killed process records nothing
    assert load_snapshot(db.engine("app"), snapshot(out), ACTOR).outcome == "inserted"
    assert db.counts()["import_record"] == 682


# --- scenario 12: the backend is terminated during the load ----------------------------------
def test_terminated_backend_rolls_back_and_failure_is_recorded(
    db: PgDatabase, tmp_path: Path
) -> None:
    snap = snapshot(stage(tmp_path, rules_csv(sibling_rows()), out="tb"))
    engine = db.engine("app", "walloc-test-victim")
    pids: list[int] = []

    @event.listens_for(engine, "connect")
    def _remember(dbapi_connection: Any, _record: Any) -> None:  # pyright: ignore[reportUnusedFunction]
        cursor = dbapi_connection.cursor()
        cursor.execute("SELECT pg_backend_pid()")
        pids.append(int(cursor.fetchone()[0]))
        cursor.close()

    def fault(name: str, number: int) -> None:
        if (name, number) == ("records", 0):
            assert db.cluster.terminate(pids[0])

    with pytest.raises(LoadError) as info:
        load_snapshot(engine, snap, ACTOR, fault=fault)
    assert (info.value.outcome, info.value.code, info.value.recorded) == (
        "failed",
        "connection_lost",
        True,
    )
    _assert_no_batch_rows(db)


# --- brief case 5: unknown commit outcomes ---------------------------------------------------
def _proxied(db: PgDatabase, proxy: Proxy) -> sa.Engine:
    url = db.url("app")
    port = proxy.start()
    return make_engine(
        url.set(host="127.0.0.1", port=port, query={"sslmode": "disable"}), "walloc-test-proxied"
    )


def _snap(tmp_path: Path, out: str) -> VerifiedStaging:
    return snapshot(stage(tmp_path, derived_synthetic_rules(), out=out))


def test_lost_acknowledgement_after_commit_is_confirmed_as_inserted(
    db: PgDatabase, tmp_path: Path
) -> None:
    url = db.url("app")
    proxy = Proxy(str(url.host), int(url.port or 5432), mode="drop_after_commit")
    engine = _proxied(db, proxy)
    try:
        result = load_snapshot(
            engine, _snap(tmp_path, "ack"), ACTOR, recovery_engine=db.engine("app")
        )
    finally:
        proxy.stop()
        engine.dispose()
    assert proxy.server_committed.is_set()
    assert (result.outcome, result.confirmed_after_reconnect) == ("inserted", True)
    counts = db.counts()
    assert counts["import_batch"] == 1 and counts["import_record"] == 2
    outcomes = db.scalar("SELECT string_agg(outcome, ',') FROM walloc.import_attempt")
    assert outcomes == "inserted"  # no contradictory failed receipt
    actions = db.scalar("SELECT string_agg(action, ',' ORDER BY action) FROM walloc.audit_event")
    assert actions == "import.inserted,import.outcome_confirmed"


def test_precommit_abort_is_confirmed_and_recorded_as_failed(
    db: PgDatabase, tmp_path: Path
) -> None:
    url = db.url("app")
    proxy = Proxy(str(url.host), int(url.port or 5432), mode="drop_before_commit")
    engine = _proxied(db, proxy)
    snap = _snap(tmp_path, "pre")
    try:
        with pytest.raises(LoadError) as info:
            load_snapshot(engine, snap, ACTOR, recovery_engine=db.engine("app"))
    finally:
        proxy.stop()
        engine.dispose()
    assert proxy.triggered.is_set() and not proxy.server_committed.is_set()
    error = info.value
    assert (error.outcome, error.code, error.recorded) == (
        "failed",
        "commit_not_acknowledged",
        True,
    )
    _assert_no_batch_rows(db)
    diagnostics = db.scalar(
        "SELECT diagnostics->>'confirmed_absent_after_reconnect' FROM walloc.import_attempt"
    )
    assert diagnostics == "true"
    assert load_snapshot(db.engine("app"), snap, ACTOR).outcome == "inserted"


def test_unreachable_after_lost_acknowledgement_reports_outcome_unknown(
    db: PgDatabase, tmp_path: Path
) -> None:
    url = db.url("app")
    proxy = Proxy(str(url.host), int(url.port or 5432), mode="drop_after_commit", refuse_after=True)
    engine = _proxied(db, proxy)
    snap = _snap(tmp_path, "unk")
    try:
        with pytest.raises(OutcomeUnknownError) as info:
            load_snapshot(engine, snap, ACTOR)  # recovery goes through the dead proxy too
    finally:
        proxy.stop()
        engine.dispose()
    unknown = info.value
    assert "walloc db attempt" in str(unknown) and unknown.attempt_id in str(unknown)
    # The commit did happen; nothing claimed a rollback or wrote a failed receipt.
    assert db.counts()["import_batch"] == 1
    assert db.scalar("SELECT count(*) FROM walloc.import_attempt WHERE outcome = 'failed'") == 0
    found = find_attempt(db.engine("app"), unknown.attempt_id)
    assert found is not None and found["outcome"] == "inserted"
    assert load_snapshot(db.engine("app"), snap, ACTOR).outcome == "replayed"
