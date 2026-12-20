"""Load limits shared by the Python API and the CLI (no database imports, so the
CLI can validate arguments without the db extra)."""

from __future__ import annotations

DEFAULT_LOCK_TIMEOUT_MS = 30_000
MAX_LOCK_TIMEOUT_MS = 3_600_000  # one hour: lock waits are always bounded


def check_lock_timeout(value: object) -> int:
    """A lock wait in milliseconds: an integer from 1 to MAX_LOCK_TIMEOUT_MS.

    PostgreSQL treats 0 as "wait forever", so zero and negative values are refused.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"lock_timeout_ms must be an integer, not {type(value).__name__}")
    if not 1 <= value <= MAX_LOCK_TIMEOUT_MS:
        raise ValueError(
            f"lock_timeout_ms must be between 1 and {MAX_LOCK_TIMEOUT_MS}; got {value} "
            "(0 would wait forever)"
        )
    return value
