"""Shared helpers for concurrency and recovery tests: a paused loader subprocess
and an engine routed through the fault-injecting TCP proxy."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from water_alloc.db.settings import make_engine
from water_alloc.legacy_import.integrity import VerifiedStaging

from db.dbfixtures import derived_synthetic_rules, snapshot, stage
from db.pgharness import PgDatabase
from db.tcpproxy import Proxy

WORKER = Path(__file__).with_name("load_worker.py")


class Worker:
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


def wait_until(predicate: Callable[[], bool], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.05)


def proxied(db: PgDatabase, proxy: Proxy) -> sa.Engine:
    url = db.url("app")
    port = proxy.start()
    return make_engine(
        url.set(host="127.0.0.1", port=port, query={"sslmode": "disable"}), "walloc-test-proxied"
    )


def dates_snapshot(tmp_path: Path, out: str) -> VerifiedStaging:
    return snapshot(stage(tmp_path, derived_synthetic_rules(), out=out))
