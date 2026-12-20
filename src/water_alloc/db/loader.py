"""Load one verified M0 snapshot into PostgreSQL, exactly once.

Transaction protocol (see docs/m1a-storage.md for the full argument):

1. Build and check the load plan offline from the verified bytes. A rejected
   snapshot is recorded as a separate attempt receipt; no batch row is written.
2. In one transaction: take a transaction-scoped advisory lock for the batch
   (bounded by ``lock_timeout``), then look up the batch.
   * Same fingerprint: exact replay. Insert only an attempt and an audit event.
   * Different fingerprint: classify and roll back. The rejected attempt and
     the incoming artifacts are then kept in a separate transaction under the
     same lock; retention is reported only once it is confirmed (see 5). The
     stored batch is never touched.
   * Absent: insert the attempt, batch, artifacts, files, records, issues and
     crosswalk, re-count what was written, then commit.
3. Any failure before COMMIT is sent leaves nothing behind (the transaction is
   rolled back or dies with its connection); a ``failed`` attempt is then
   recorded separately, best effort.
4. A failure while COMMIT is in flight makes the outcome unknown. The loader
   reconnects, waits for the same advisory lock (so the original transaction
   has finished one way or the other) and looks up its own attempt ID:
   found means committed, but only if its outcome, batch ID and artifact
   fingerprint (and the stored batch or retained artifacts) match this load;
   absent means it can no longer commit and is recorded as failed. A mismatch,
   an unreachable database or an expired lock wait raise OutcomeUnknownError
   with the attempt ID: nothing is confirmed or recorded and no rollback is
   claimed.
5. Conflict retention follows the same rules: a failure before its COMMIT is a
   confirmed retention failure (``failed``/``conflict_retention_failed``); a
   lost acknowledgement is resolved by the recovery lookup of step 4.

Every transaction runs at READ COMMITTED, set explicitly per connection and
checked by ``_prepare``: the lookups after the advisory lock rely on a fresh
statement snapshot. ``lock_timeout_ms`` must be a positive bounded integer.
Batch sealing (migration 0004) makes the database refuse any child row that is
not inserted by the transaction that created its batch.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

from water_alloc import __version__
from water_alloc.contracts.model import CONTRACT, Contract
from water_alloc.db import schema as s
from water_alloc.db.conflict import classify_conflict
from water_alloc.db.limits import (
    DEFAULT_LOCK_TIMEOUT_MS,
    check_lock_timeout,
)
from water_alloc.db.plan import LoadPlan, SnapshotRejectedError, build_load_plan
from water_alloc.db.projection import representable
from water_alloc.db.settings import DatabaseConfigError
from water_alloc.legacy_import.integrity import VerifiedStaging

Fault = Callable[[str, int], None]
CHUNK = 500
ISOLATION = "READ COMMITTED"


@dataclass(frozen=True)
class LoadResult:
    outcome: str  # "inserted" | "replayed"
    attempt_id: str
    batch_id: str
    fingerprint: str
    counts: dict[str, int]
    incomplete: dict[str, int]
    confirmed_after_reconnect: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "attempt_id": self.attempt_id,
            "batch_id": self.batch_id,
            "artifact_fingerprint": self.fingerprint,
            "counts": self.counts,
            "incomplete_projections": self.incomplete,
            "confirmed_after_reconnect": self.confirmed_after_reconnect,
        }


class LoadError(Exception):
    """The load did not commit a batch. ``recorded`` says whether an attempt receipt
    was written; the message is for the local operator only."""

    def __init__(
        self,
        outcome: str,
        code: str,
        message: str,
        attempt_id: str,
        batch_id: str | None = None,
        recorded: bool = True,
        conflict_class: str | None = None,
        conflict_paths: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.code = code
        self.attempt_id = attempt_id
        self.batch_id = batch_id
        self.recorded = recorded
        self.conflict_class = conflict_class
        self.conflict_paths = conflict_paths or []

    def to_json(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "error_code": self.code,
            "attempt_id": self.attempt_id,
            "batch_id": self.batch_id,
            "attempt_recorded": self.recorded,
            "conflict_class": self.conflict_class,
            "conflict_paths": self.conflict_paths,
            "message": str(self),
        }


class OutcomeUnknownError(Exception):
    """COMMIT was sent but not acknowledged, and recovery could not establish what
    happened. Nothing was confirmed or recorded; no rollback is claimed.

    ``code`` is ``commit_unacknowledged`` (database unreachable or the recovery
    lock wait expired), ``recovery_mismatch`` (an attempt with this ID exists but
    does not match this load) or ``conflict_retention_unknown`` (the same, for
    the transaction that keeps a conflicting variant's artifacts)."""

    def __init__(
        self,
        attempt_id: str,
        batch_id: str,
        fingerprint: str,
        *,
        code: str = "commit_unacknowledged",
        detail: str | None = None,
    ) -> None:
        lookup = f"run `walloc db attempt {attempt_id}`"
        if code == "recovery_mismatch":
            message = (
                f"outcome unknown for attempt {attempt_id} (batch {batch_id}): COMMIT was not "
                "acknowledged, and the attempt found after reconnecting does not match this "
                f"load ({detail}). Nothing was confirmed or recorded. Investigate ({lookup}) "
                "before retrying."
            )
        elif code == "conflict_retention_unknown":
            message = (
                f"batch {batch_id} already exists with different artifacts and is unchanged. "
                f"COMMIT of the conflict receipt {attempt_id} was not acknowledged and could "
                "not be checked, so whether the incoming artifacts were retained is unknown. "
                f"When the database is reachable, {lookup}; if it is absent or not "
                "rejected_conflict, rerun the same load (it is rejected again and retains "
                "the evidence)."
            )
        else:
            message = (
                f"outcome unknown for attempt {attempt_id} (batch {batch_id}): COMMIT was "
                "sent but not acknowledged, and recovery could not check it. When the "
                f"database is reachable, {lookup}; if no attempt is found, rerun the same "
                "load (an exact replay is safe)."
            )
        super().__init__(message)
        self.attempt_id = attempt_id
        self.batch_id = batch_id
        self.fingerprint = fingerprint
        self.code = code
        self.detail = detail

    def to_json(self) -> dict[str, Any]:
        return {
            "outcome": "outcome_unknown",
            "error_code": self.code,
            "attempt_id": self.attempt_id,
            "batch_id": self.batch_id,
            "artifact_fingerprint": self.fingerprint,
            "message": str(self),
        }


class _WrittenMismatchError(Exception):
    pass


class _RecoveryMismatchError(Exception):
    pass


@dataclass
class _Context:
    actor: str
    source_label: str | None
    attempt_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    trace_id: str = field(default_factory=lambda: str(uuid.uuid4()))


def _actor(actor: str) -> str:
    if not isinstance(actor, str) or not actor.strip():  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("an explicit, non-blank actor label is required")
    if not representable(actor):
        raise ValueError("the actor label contains U+0000 or an unpaired surrogate")
    return actor


def lock_key(batch_id: str) -> int:
    """Transaction advisory lock key: the first 8 bytes of the batch UUID, signed."""
    return int.from_bytes(uuid.UUID(batch_id).bytes[:8], "big", signed=True)


def _connect(engine: sa.Engine) -> sa.Connection:
    """A connection whose transactions run at READ COMMITTED, whatever the server,
    database, role or engine default is."""
    return engine.connect().execution_options(isolation_level=ISOLATION)


def _prepare(conn: sa.Connection, lock_timeout_ms: int) -> None:
    encoding = conn.execute(sa.text("SELECT current_setting('server_encoding')")).scalar_one()
    if encoding != "UTF8":
        raise DatabaseConfigError(f"server_encoding is {encoding}; M1a requires UTF8")
    isolation = conn.execute(
        sa.text("SELECT current_setting('transaction_isolation')")
    ).scalar_one()
    if isolation != ISOLATION.lower():
        raise DatabaseConfigError(
            f"transaction isolation is {isolation}; the M1a load protocol requires read committed"
        )
    conn.execute(
        sa.text("SELECT set_config('lock_timeout', :value, true)"),
        {"value": f"{lock_timeout_ms}ms"},
    )


def _lock(conn: sa.Connection, batch_id: str) -> None:
    conn.execute(sa.select(sa.func.pg_advisory_xact_lock(lock_key(batch_id))))


def _insert_attempt(
    conn: sa.Connection,
    ctx: _Context,
    outcome: str,
    *,
    batch_id: str | None = None,
    fingerprint: str | None = None,
    error_code: str | None = None,
    failure_stage: str | None = None,
    conflict_class: str | None = None,
    conflict_paths: list[str] | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        s.import_attempt.insert(),
        {
            "attempt_id": ctx.attempt_id,
            "outcome": outcome,
            "claimed_batch_id": batch_id,
            "artifact_fingerprint": fingerprint,
            "conflict_class": conflict_class,
            "conflict_paths": conflict_paths,
            "error_code": error_code,
            "failure_stage": failure_stage,
            "diagnostics": diagnostics or {},
            "actor_label": ctx.actor,
            "actor_authenticated": False,
            "source_label": ctx.source_label,
            "tool_version": __version__,
            "trace_id": ctx.trace_id,
        },
    )


def _audit(
    conn: sa.Connection,
    ctx: _Context,
    action: str,
    batch_id: str | None,
    detail: dict[str, Any],
) -> None:
    conn.execute(
        s.audit_event.insert(),
        {
            "event_id": str(uuid.uuid4()),
            "action": action,
            "actor_label": ctx.actor,
            "actor_authenticated": False,
            "attempt_id": ctx.attempt_id,
            "batch_id": batch_id,
            "trace_id": ctx.trace_id,
            "detail": detail,
        },
    )


def _valid_uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        return None


def record_rejection(
    engine: sa.Engine,
    actor: str,
    source_label: str | None,
    outcome: str,
    code: str,
    *,
    batch_id: str | None = None,
    fingerprint: str | None = None,
    failure_stage: str | None = None,
    diagnostics: dict[str, Any] | None = None,
    ctx: _Context | None = None,
) -> tuple[str, bool]:
    """Record a rejected or failed attempt in its own transaction (redacted metadata
    only). Returns (attempt_id, recorded); never raises for database errors."""
    context = ctx or _Context(_actor(actor), source_label)
    try:
        with _connect(engine) as conn, conn.begin():
            _prepare(conn, DEFAULT_LOCK_TIMEOUT_MS)
            _insert_attempt(
                conn,
                context,
                outcome,
                batch_id=batch_id,
                fingerprint=fingerprint,
                error_code=code,
                failure_stage=failure_stage,
                diagnostics=diagnostics,
            )
            action = "import.failed" if outcome == "failed" else "import.rejected"
            _audit(conn, context, action, batch_id, {"outcome": outcome, "error_code": code})
    except (sa_exc.SQLAlchemyError, DatabaseConfigError):
        return context.attempt_id, False
    return context.attempt_id, True


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, _WrittenMismatchError):
        return "count_verification_failed"
    if isinstance(exc, sa_exc.DBAPIError):
        orig: object = exc.orig
        sqlstate: str | None = getattr(orig, "sqlstate", None)
        if sqlstate == "55P03":
            return "lock_timeout"
        if sqlstate is not None and sqlstate.startswith("23"):
            return "constraint_violation"
        if exc.connection_invalidated or sqlstate is None or sqlstate.startswith("08"):
            return "connection_lost"
        if sqlstate == "57P01":
            return "connection_lost"
        return f"database_error_{sqlstate}"
    if isinstance(exc, DatabaseConfigError):
        return "database_config"
    return "unexpected_error"


def _insert_batch(conn: sa.Connection, plan: LoadPlan, ctx: _Context, fault: Fault | None) -> None:
    conn.execute(s.import_batch.insert(), {**plan.batch_row, "load_attempt_id": ctx.attempt_id})
    conn.execute(s.import_artifact.insert(), plan.artifact_rows)
    conn.execute(s.import_file.insert(), plan.file_rows)
    if plan.rejected_rows:
        conn.execute(s.import_rejected_input.insert(), plan.rejected_rows)
    for index in range(0, max(len(plan.record_rows), 1), CHUNK):
        chunk = plan.record_rows[index : index + CHUNK]
        if chunk:
            conn.execute(s.import_record.insert(), chunk)
            ids = {(r["record_id"]) for r in chunk}
            issues = [i for i in plan.issue_rows if i["record_id"] in ids]
            if issues:
                conn.execute(s.import_issue.insert(), issues)
        if fault is not None:
            fault("records", index // CHUNK)
    if plan.crosswalk_rows:
        conn.execute(s.crosswalk_proposal.insert(), plan.crosswalk_rows)


def _verify_written(conn: sa.Connection, plan: LoadPlan) -> None:
    """Count what this transaction wrote and compare with the plan."""
    batch = plan.batch_id
    r = s.import_record
    by_sheet = {
        (row.sheet, row.disposition): row.n
        for row in conn.execute(
            sa.select(r.c.sheet, r.c.disposition, sa.func.count().label("n"))
            .where(r.c.batch_id == batch)
            .group_by(r.c.sheet, r.c.disposition)
        )
    }
    if by_sheet != plan.expected_by_sheet:
        raise _WrittenMismatchError("per-sheet record counts differ from the snapshot")

    def count(table: sa.Table) -> int:
        return conn.execute(
            sa.select(sa.func.count()).select_from(table).where(table.c.batch_id == batch)
        ).scalar_one()

    expected = plan.counts()
    actual = {
        "files": count(s.import_file),
        "rejected_inputs": count(s.import_rejected_input),
        "records": count(s.import_record),
        "issues": count(s.import_issue),
        "crosswalk": count(s.crosswalk_proposal),
        "artifacts": count(s.import_artifact),
    }
    for key, value in actual.items():
        if value != expected[key]:
            raise _WrittenMismatchError(f"{key}: wrote {value}, snapshot has {expected[key]}")
    a = s.import_artifact
    stored_fingerprint = conn.execute(
        sa.select(sa.func.encode(sa.func.sha256(a.c.content), "hex")).where(
            a.c.batch_id == batch, a.c.name == "artifacts.sha256"
        )
    ).scalar_one()
    if stored_fingerprint != plan.fingerprint:
        raise _WrittenMismatchError("stored artifacts.sha256 does not match the fingerprint")


def load_snapshot(
    engine: sa.Engine,
    snap: VerifiedStaging,
    actor: str,
    source_label: str | None = None,
    *,
    lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS,
    fault: Fault | None = None,
    recovery_engine: sa.Engine | None = None,
    contract: Contract = CONTRACT,
) -> LoadResult:
    """Load a verified snapshot. Returns inserted or replayed; raises LoadError or
    OutcomeUnknownError. See the module docstring for the protocol."""
    check_lock_timeout(lock_timeout_ms)
    if source_label is not None and not representable(source_label):
        raise ValueError("the source label contains U+0000 or an unpaired surrogate")
    ctx = _Context(_actor(actor), source_label)
    batch_hint = _valid_uuid(snap.batch_id)
    try:
        plan = build_load_plan(snap, contract)
    except SnapshotRejectedError as exc:
        _, recorded = record_rejection(
            engine,
            actor,
            source_label,
            exc.outcome,
            exc.code,
            batch_id=batch_hint,
            fingerprint=snap.fingerprint,
            failure_stage="plan",
            ctx=ctx,
        )
        raise LoadError(
            exc.outcome, exc.code, str(exc), ctx.attempt_id, batch_hint, recorded
        ) from exc

    detail = {
        "artifact_fingerprint": plan.fingerprint,
        "counts": plan.counts(),
        "incomplete_projections": plan.incomplete(),
        "loader_tool_version": __version__,
    }
    stage = "connect"
    commit_sent: str | None = None  # the outcome being committed, once COMMIT is sent
    conflict: tuple[str, list[str]] | None = None
    try:
        with _connect(engine) as conn:
            tx = conn.begin()
            stage = "lock"
            _prepare(conn, lock_timeout_ms)
            _lock(conn, plan.batch_id)
            if fault is not None:
                fault("locked", 0)
            stage = "lookup"
            existing = conn.execute(
                sa.select(s.import_batch.c.artifact_fingerprint).where(
                    s.import_batch.c.batch_id == plan.batch_id
                )
            ).scalar_one_or_none()
            if existing == plan.fingerprint:
                stage = "replay"
                _insert_attempt(
                    conn,
                    ctx,
                    "replayed",
                    batch_id=plan.batch_id,
                    fingerprint=plan.fingerprint,
                    diagnostics=detail,
                )
                _audit(conn, ctx, "import.replayed", plan.batch_id, detail)
                stage = "commit"
                commit_sent = "replayed"
                tx.commit()
                return LoadResult(
                    "replayed",
                    ctx.attempt_id,
                    plan.batch_id,
                    plan.fingerprint,
                    plan.counts(),
                    plan.incomplete(),
                )
            if existing is not None:
                stage = "classify"
                a = s.import_artifact
                stored = {
                    row.name: bytes(row.content)
                    for row in conn.execute(
                        sa.select(a.c.name, a.c.content).where(a.c.batch_id == plan.batch_id)
                    )
                }
                conflict = classify_conflict(stored, snap.artifacts)
                tx.rollback()
            else:
                stage = "insert"
                _insert_attempt(
                    conn,
                    ctx,
                    "inserted",
                    batch_id=plan.batch_id,
                    fingerprint=plan.fingerprint,
                    diagnostics=detail,
                )
                _insert_batch(conn, plan, ctx, fault)
                stage = "verify"
                _verify_written(conn, plan)
                if fault is not None:
                    fault("before_commit", 0)
                _audit(conn, ctx, "import.inserted", plan.batch_id, detail)
                stage = "commit"
                commit_sent = "inserted"
                tx.commit()
                return LoadResult(
                    "inserted",
                    ctx.attempt_id,
                    plan.batch_id,
                    plan.fingerprint,
                    plan.counts(),
                    plan.incomplete(),
                )
    except Exception as exc:
        if commit_sent is not None:
            return _resolve_after_commit_error(
                recovery_engine or engine, ctx, plan, commit_sent, lock_timeout_ms, exc
            )
        code = _error_code(exc)
        _, recorded = record_rejection(
            recovery_engine or engine,
            actor,
            source_label,
            "failed",
            code,
            batch_id=plan.batch_id,
            fingerprint=plan.fingerprint,
            failure_stage=stage,
            diagnostics={"exception": type(exc).__name__, "committed": False},
            ctx=ctx,
        )
        raise LoadError(
            "failed",
            code,
            f"load failed during {stage} and was not committed ({type(exc).__name__}: {exc})",
            ctx.attempt_id,
            plan.batch_id,
            recorded,
        ) from exc

    assert conflict is not None
    klass, paths = conflict
    raise _retain_conflict(
        engine, recovery_engine or engine, ctx, plan, klass, paths, lock_timeout_ms, fault
    )


def _conflict_error(
    ctx: _Context, plan: LoadPlan, klass: str, paths: list[str], *, after_reconnect: bool = False
) -> LoadError:
    how = " (confirmed after reconnecting)" if after_reconnect else ""
    return LoadError(
        "rejected_conflict",
        "artifact_fingerprint_conflict",
        f"batch {plan.batch_id} already exists with different artifacts ({klass}); the stored "
        f"batch is unchanged. The incoming artifacts are retained with attempt "
        f"{ctx.attempt_id}{how}.",
        ctx.attempt_id,
        plan.batch_id,
        True,
        klass,
        paths,
    )


def _attempt_artifacts(conn: sa.Connection, attempt_id: str) -> dict[str, str]:
    """Retained artifacts of an attempt: name -> digest of the stored bytes (as the
    database computes it, not as the row claims)."""
    aa = s.import_attempt_artifact
    return {
        row.name: row.digest
        for row in conn.execute(
            sa.select(
                aa.c.name, sa.func.encode(sa.func.sha256(aa.c.content), "hex").label("digest")
            ).where(aa.c.attempt_id == attempt_id)
        )
    }


def _retain_conflict(
    engine: sa.Engine,
    recovery_engine: sa.Engine,
    ctx: _Context,
    plan: LoadPlan,
    klass: str,
    paths: list[str],
    lock_timeout_ms: int,
    fault: Fault | None,
) -> LoadError:
    """Keep a rejected variant's artifacts with its attempt, and report only what is
    confirmed. Returns the error to raise; raises OutcomeUnknownError itself."""
    expected = {row["name"]: row["sha256"] for row in plan.artifact_rows}
    commit_sent = False
    try:
        with _connect(engine) as conn:
            tx = conn.begin()
            _prepare(conn, lock_timeout_ms)
            _lock(conn, plan.batch_id)
            _insert_attempt(
                conn,
                ctx,
                "rejected_conflict",
                batch_id=plan.batch_id,
                fingerprint=plan.fingerprint,
                error_code="artifact_fingerprint_conflict",
                failure_stage="classify",
                conflict_class=klass,
                conflict_paths=paths,
            )
            if fault is not None:
                fault("conflict_artifacts", 0)
            conn.execute(
                s.import_attempt_artifact.insert(),
                [
                    {
                        "attempt_id": ctx.attempt_id,
                        "name": row["name"],
                        "sha256": row["sha256"],
                        "size_bytes": row["size_bytes"],
                        "content": row["content"],
                    }
                    for row in plan.artifact_rows
                ],
            )
            if _attempt_artifacts(conn, ctx.attempt_id) != expected:
                raise _WrittenMismatchError("retained conflict artifacts differ from the snapshot")
            _audit(
                conn,
                ctx,
                "import.conflict",
                plan.batch_id,
                {
                    "conflict_class": klass,
                    "conflict_paths": paths,
                    "incoming_fingerprint": plan.fingerprint,
                    "artifacts_retained": len(expected),
                },
            )
            if fault is not None:
                fault("conflict_before_commit", 0)
            commit_sent = True
            tx.commit()
    except Exception as exc:
        if commit_sent:
            present, recorded = _recover(
                recovery_engine,
                ctx,
                plan,
                "rejected_conflict",
                lock_timeout_ms,
                exc,
                absent_code="conflict_retention_failed",
                unknown_code="conflict_retention_unknown",
            )
            if present:
                return _conflict_error(ctx, plan, klass, paths, after_reconnect=True)
            confirmed = "COMMIT of the conflict receipt was not acknowledged and, after "
            confirmed += "reconnecting, the receipt is confirmed absent"
        else:
            _, recorded = record_rejection(
                recovery_engine,
                ctx.actor,
                ctx.source_label,
                "failed",
                "conflict_retention_failed",
                batch_id=plan.batch_id,
                fingerprint=plan.fingerprint,
                failure_stage="retain_conflict",
                diagnostics={
                    "exception": type(exc).__name__,
                    "error_code": _error_code(exc),
                    "conflict_class": klass,
                    "conflict_paths": paths,
                    "artifacts_retained": False,
                },
                ctx=ctx,
            )
            confirmed = (
                f"keeping them failed before COMMIT ({type(exc).__name__}), so nothing of "
                "that transaction can commit"
            )
        return LoadError(
            "failed",
            "conflict_retention_failed",
            f"batch {plan.batch_id} already exists with different artifacts ({klass}); the "
            f"stored batch is unchanged. The incoming artifacts were NOT retained: {confirmed}. "
            "Rerun the same load to retry; it is rejected again and keeps the evidence.",
            ctx.attempt_id,
            plan.batch_id,
            recorded,
            klass,
            paths,
        )
    return _conflict_error(ctx, plan, klass, paths)


def _recovered(conn: sa.Connection, ctx: _Context, plan: LoadPlan, expected: str) -> bool:
    """Look up this load's attempt after a lost acknowledgement. True if it committed
    and every recovered detail matches; False if absent; _RecoveryMismatchError if an
    attempt with this ID exists but is not the transaction this load committed."""
    a, b = s.import_attempt, s.import_batch
    row = conn.execute(
        sa.select(a.c.outcome, a.c.claimed_batch_id, a.c.artifact_fingerprint).where(
            a.c.attempt_id == ctx.attempt_id
        )
    ).first()
    if row is None:
        return False
    problems: list[str] = []
    if row.outcome != expected:
        problems.append(f"outcome {row.outcome} instead of {expected}")
    if row.claimed_batch_id is None or str(row.claimed_batch_id) != plan.batch_id:
        problems.append("a different batch ID")
    if row.artifact_fingerprint != plan.fingerprint:
        problems.append("a different artifact fingerprint")
    if not problems and expected in ("inserted", "replayed"):
        batch = conn.execute(
            sa.select(b.c.artifact_fingerprint, b.c.load_attempt_id).where(
                b.c.batch_id == plan.batch_id
            )
        ).first()
        if batch is None or batch.artifact_fingerprint != plan.fingerprint:
            problems.append("the stored batch does not carry this fingerprint")
        elif expected == "inserted" and str(batch.load_attempt_id) != ctx.attempt_id:
            problems.append("the stored batch was inserted by another attempt")
    if not problems and expected == "rejected_conflict":
        wanted = {r["name"]: r["sha256"] for r in plan.artifact_rows}
        if _attempt_artifacts(conn, ctx.attempt_id) != wanted:
            problems.append("the retained artifacts differ from the snapshot")
    if problems:
        raise _RecoveryMismatchError("; ".join(problems))
    return True


def _recover(
    engine: sa.Engine,
    ctx: _Context,
    plan: LoadPlan,
    expected: str,
    lock_timeout_ms: int,
    original: BaseException,
    *,
    absent_code: str,
    unknown_code: str,
) -> tuple[bool, bool]:
    """COMMIT of ``expected`` was sent and not acknowledged. Reconnect, wait on the
    same batch lock (so the original transaction has ended and is visible if it
    committed), and look the attempt up. Returns (committed, receipt_recorded);
    raises OutcomeUnknownError when that cannot be established."""
    try:
        with _connect(engine) as conn:
            tx = conn.begin()
            _prepare(conn, lock_timeout_ms)
            _lock(conn, plan.batch_id)
            present = _recovered(conn, ctx, plan, expected)
            try:
                if present:
                    _audit(
                        conn,
                        ctx,
                        "import.outcome_confirmed",
                        plan.batch_id,
                        {"outcome": expected, "confirmed_after_reconnect": True},
                    )
                else:
                    _insert_attempt(
                        conn,
                        ctx,
                        "failed",
                        batch_id=plan.batch_id,
                        fingerprint=plan.fingerprint,
                        error_code=absent_code,
                        failure_stage="commit",
                        diagnostics={
                            "exception": type(original).__name__,
                            "committed": False,
                            "intended_outcome": expected,
                            "confirmed_absent_after_reconnect": True,
                        },
                    )
                    _audit(
                        conn,
                        ctx,
                        "import.failed",
                        plan.batch_id,
                        {"error_code": absent_code, "confirmed_absent": True},
                    )
                tx.commit()
                recorded = True
            except sa_exc.SQLAlchemyError:
                recorded = False  # the outcome is known; only its receipt is missing
    except _RecoveryMismatchError as exc:
        raise OutcomeUnknownError(
            ctx.attempt_id,
            plan.batch_id,
            plan.fingerprint,
            code="recovery_mismatch",
            detail=str(exc),
        ) from original
    except (sa_exc.SQLAlchemyError, DatabaseConfigError) as exc:
        raise OutcomeUnknownError(
            ctx.attempt_id, plan.batch_id, plan.fingerprint, code=unknown_code
        ) from exc
    return present, recorded


def _resolve_after_commit_error(
    engine: sa.Engine,
    ctx: _Context,
    plan: LoadPlan,
    expected: str,
    lock_timeout_ms: int,
    original: BaseException,
) -> LoadResult:
    """COMMIT of ``expected`` (inserted or replayed) failed to acknowledge."""
    present, recorded = _recover(
        engine,
        ctx,
        plan,
        expected,
        lock_timeout_ms,
        original,
        absent_code="commit_not_acknowledged",
        unknown_code="commit_unacknowledged",
    )
    if present:
        return LoadResult(
            expected,
            ctx.attempt_id,
            plan.batch_id,
            plan.fingerprint,
            plan.counts(),
            plan.incomplete(),
            confirmed_after_reconnect=True,
        )
    raise LoadError(
        "failed",
        "commit_not_acknowledged",
        "COMMIT was not acknowledged; after reconnecting, the attempt is confirmed absent "
        "(the transaction did not commit). Rerunning the load is safe.",
        ctx.attempt_id,
        plan.batch_id,
        recorded,
    ) from original


def find_attempt(engine: sa.Engine, attempt_id: str) -> dict[str, Any] | None:
    """Recovery lookup for an attempt ID (used by `walloc db attempt`)."""
    a = s.import_attempt
    with engine.connect() as conn:
        row = conn.execute(
            sa.select(
                a.c.attempt_id,
                a.c.outcome,
                a.c.claimed_batch_id,
                a.c.artifact_fingerprint,
                a.c.error_code,
                a.c.failure_stage,
                a.c.conflict_class,
                a.c.conflict_paths,
                a.c.actor_label,
                a.c.actor_authenticated,
                a.c.recorded_at,
            ).where(a.c.attempt_id == attempt_id)
        ).first()
    if row is None:
        return None
    result = dict(row._mapping)  # pyright: ignore[reportPrivateUsage]
    result["recorded_at"] = result["recorded_at"].isoformat()
    return result


def batch_summary(engine: sa.Engine, batch_id: str) -> dict[str, Any] | None:
    """Counts by sheet and disposition, projection gaps and the load receipts."""
    b, r, i, a = s.import_batch, s.import_record, s.import_issue, s.import_attempt
    with engine.connect() as conn:
        batch = conn.execute(
            sa.select(
                b.c.batch_id,
                b.c.artifact_fingerprint,
                b.c.contract_version,
                b.c.tool_version,
                b.c.files_count,
                b.c.staged_count,
                b.c.quarantined_count,
                b.c.empty_padding_count,
                b.c.load_attempt_id,
                b.c.loaded_at,
            ).where(b.c.batch_id == batch_id)
        ).first()
        if batch is None:
            return None
        sheets = [
            {
                "sheet": row.sheet,
                "disposition": row.disposition,
                "records": row.n,
                "incomplete_projections": row.incomplete,
            }
            for row in conn.execute(
                sa.select(
                    r.c.sheet,
                    r.c.disposition,
                    sa.func.count().label("n"),
                    sa.func.count().filter(sa.not_(r.c.projection_complete)).label("incomplete"),
                )
                .where(r.c.batch_id == batch_id)
                .group_by(r.c.sheet, r.c.disposition)
                .order_by(r.c.sheet, r.c.disposition)
            )
        ]
        issues = conn.execute(
            sa.select(
                sa.func.count(),
                sa.func.count().filter(sa.not_(i.c.projection_complete)),
            ).where(i.c.batch_id == batch_id)
        ).one()
        attempts = [
            {"attempt_id": row.attempt_id, "outcome": row.outcome, "error_code": row.error_code}
            for row in conn.execute(
                sa.select(a.c.attempt_id, a.c.outcome, a.c.error_code)
                .where(a.c.claimed_batch_id == batch_id)
                .order_by(a.c.recorded_at, a.c.attempt_id)
            )
        ]
    summary = dict(batch._mapping)  # pyright: ignore[reportPrivateUsage]
    summary["loaded_at"] = summary["loaded_at"].isoformat()
    summary["sheets"] = sheets
    summary["issues"] = {"total": issues[0], "incomplete_projections": issues[1]}
    summary["attempts"] = attempts
    return summary
