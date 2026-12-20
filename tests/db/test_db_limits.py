"""M1A-007: lock waits are always bounded (offline; no database is contacted)."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, cast

import pytest
import sqlalchemy as sa

from water_alloc.cli import main as walloc
from water_alloc.db.limits import DEFAULT_LOCK_TIMEOUT_MS, MAX_LOCK_TIMEOUT_MS, check_lock_timeout
from water_alloc.db.loader import load_snapshot

from db.dbfixtures import derived_synthetic_rules, snapshot, stage


class _UntouchableEngine:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the engine was used ({name}) before the arguments were checked")


@pytest.mark.parametrize("value", [1, 250, DEFAULT_LOCK_TIMEOUT_MS, MAX_LOCK_TIMEOUT_MS])
def test_positive_bounded_values_are_accepted(value: int) -> None:
    assert check_lock_timeout(value) == value


@pytest.mark.parametrize(
    "value", [0, -1, -30_000, MAX_LOCK_TIMEOUT_MS + 1, True, False, 1.5, "100", None]
)
def test_zero_negative_unbounded_and_non_integers_are_refused(value: object) -> None:
    with pytest.raises(ValueError, match="lock_timeout_ms"):
        check_lock_timeout(value)


def test_default_is_bounded_and_shared() -> None:
    default = inspect.signature(load_snapshot).parameters["lock_timeout_ms"].default
    assert default == DEFAULT_LOCK_TIMEOUT_MS == check_lock_timeout(DEFAULT_LOCK_TIMEOUT_MS)


@pytest.mark.parametrize("value", [0, -1])
def test_api_refuses_before_touching_the_database(tmp_path: Path, value: int) -> None:
    snap = snapshot(stage(tmp_path, derived_synthetic_rules(), out="a"))
    engine = cast(sa.Engine, _UntouchableEngine())
    with pytest.raises(ValueError, match="lock_timeout_ms"):
        load_snapshot(engine, snap, "tester", lock_timeout_ms=value)


@pytest.mark.parametrize("value", ["0", "-5", "abc", str(MAX_LOCK_TIMEOUT_MS + 1)])
def test_cli_refuses_before_connecting(
    value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("WA_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit) as info:
        walloc(["db", "load", "--staging", "x", "--actor", "a", "--lock-timeout-ms", value])
    assert info.value.code == 2
    err = capsys.readouterr().err
    assert "--lock-timeout-ms" in err and "is not set" not in err


@pytest.mark.parametrize("value", [None, "1", str(MAX_LOCK_TIMEOUT_MS)])
def test_cli_accepts_default_and_valid_values(
    value: str | None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Valid values pass argument parsing and reach configuration (which then fails
    here only because no database URL is set)."""
    monkeypatch.delenv("WA_DATABASE_URL", raising=False)
    extra = [] if value is None else ["--lock-timeout-ms", value]
    assert walloc(["db", "load", "--staging", "x", "--actor", "a", *extra]) == 2
    assert "WA_DATABASE_URL is not set" in capsys.readouterr().err
