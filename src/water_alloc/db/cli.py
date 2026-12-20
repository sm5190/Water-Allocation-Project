"""`walloc db` commands. URLs come from environment variables and are never printed.

Exit codes: 0 inserted, replayed or found; 1 snapshot rejected (integrity,
inconsistency, unsupported, unrepresentable or conflict) or attempt/batch not
found; 2 load failed and was not committed, or configuration error;
3 commit outcome unknown (see the printed recovery instructions).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

from water_alloc.db import migrate
from water_alloc.db.loader import (
    LoadError,
    OutcomeUnknownError,
    batch_summary,
    find_attempt,
    load_snapshot,
    record_rejection,
)
from water_alloc.db.settings import DatabaseConfigError, describe, make_engine, url_from_env
from water_alloc.legacy_import.integrity import StagingIntegrityError, verify_staging_full

Emit = Callable[[object], None]


def _error(message: str) -> int:
    print(f"walloc: error: {message}", file=sys.stderr)
    return 2


def run(args: argparse.Namespace, emit: Emit) -> int:
    try:
        url = url_from_env(args.url_env)
    except DatabaseConfigError as exc:
        return _error(str(exc))
    try:
        if args.db_command == "migrate":
            return _migrate(args, url, emit)
        engine = make_engine(url)
        try:
            if args.db_command == "load":
                return _load(args, engine, emit)
            if args.db_command == "show":
                summary = batch_summary(engine, args.batch_id)
                if summary is None:
                    emit({"batch_id": args.batch_id, "found": False})
                    return 1
                emit(summary)
                return 0
            if args.db_command == "attempt":
                attempt = find_attempt(engine, args.attempt_id)
                emit(
                    {"attempt_id": args.attempt_id, "found": attempt is not None, **(attempt or {})}
                )
                return 0 if attempt is not None else 1
        finally:
            engine.dispose()
    except DatabaseConfigError as exc:
        return _error(str(exc))
    except sa_exc.SQLAlchemyError as exc:
        return _error(f"database error at {describe(url)}: {type(exc).__name__}")
    return 2


def _migrate(args: argparse.Namespace, url: Any, emit: Emit) -> int:
    if args.check:
        migrate.check(url)
        emit({"database": describe(url), "drift": False})
        return 0
    if args.current:
        emit({"database": describe(url), "revision": migrate.current_revision(url)})
        return 0
    if args.downgrade is not None:
        migrate.downgrade(url, args.downgrade, allow_data_loss=args.allow_data_loss)
    else:
        migrate.upgrade(url, args.upgrade or "head")
    emit({"database": describe(url), "revision": migrate.current_revision(url)})
    return 0


def _load(args: argparse.Namespace, engine: sa.Engine, emit: Emit) -> int:
    if not args.actor.strip():
        return _error("--actor must be a non-blank, self-declared label")
    try:
        snapshot = verify_staging_full(args.staging)
    except StagingIntegrityError as exc:
        attempt_id, recorded = record_rejection(
            engine,
            args.actor,
            args.label,
            "rejected_integrity",
            "staging_integrity_failed",
            failure_stage="verify",
        )
        print(f"walloc: error: {exc}", file=sys.stderr)
        emit(
            {
                "outcome": "rejected_integrity",
                "attempt_id": attempt_id,
                "attempt_recorded": recorded,
            }
        )
        return 1
    try:
        result = load_snapshot(
            engine, snapshot, args.actor, args.label, lock_timeout_ms=args.lock_timeout_ms
        )
    except OutcomeUnknownError as exc:
        emit(exc.to_json())
        print(f"walloc: {exc}", file=sys.stderr)
        return 3
    except LoadError as exc:
        emit(exc.to_json())
        return 2 if exc.outcome == "failed" else 1
    emit(result.to_json())
    return 0
