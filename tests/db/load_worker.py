"""Subprocess loader used by integration tests (never by production code).

Usage: python load_worker.py STAGING_DIR PAUSE_STAGE PAUSE_INDEX CONTROL_DIR

The database URL arrives in WA_TEST_WORKER_URL (environment, never argv). At the
named fault stage the worker writes CONTROL_DIR/ready (containing its backend
PID) and waits until CONTROL_DIR/continue exists; a test may kill it instead.
The final result is written to CONTROL_DIR/result.json.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import make_url

from water_alloc.db.loader import LoadError, load_snapshot
from water_alloc.db.settings import make_engine
from water_alloc.legacy_import.integrity import verify_staging_full


def main() -> int:
    staging, stage, index, control = sys.argv[1], sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])
    engine = make_engine(make_url(os.environ["WA_TEST_WORKER_URL"]), "walloc-test-worker")
    snap = verify_staging_full(Path(staging))
    pids: list[int] = []

    @event.listens_for(engine, "connect")
    def _remember(dbapi_connection: object, _record: object) -> None:  # pyright: ignore[reportUnusedFunction]
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("SELECT pg_backend_pid()")
        pids.append(int(cursor.fetchone()[0]))
        cursor.close()
        dbapi_connection.rollback()  # type: ignore[attr-defined]  # leave it idle, as the pool would

    def fault(name: str, number: int) -> None:
        if (name, number) == (stage, index):
            (control / "ready").write_text(str(pids[0]), encoding="utf-8")
            while not (control / "continue").exists():
                time.sleep(0.05)

    try:
        result = load_snapshot(engine, snap, "worker", fault=fault).to_json()
    except LoadError as exc:
        result = exc.to_json()
    (control / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
