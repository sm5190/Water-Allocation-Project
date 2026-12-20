"""What PostgreSQL text and JSONB can represent, decided on decoded values.

PostgreSQL ``text`` and ``jsonb`` cannot hold U+0000, and neither accepts a lone
surrogate (it is not encodable as UTF-8). Detection runs on the decoded Python
value: a real U+0000 character is unrepresentable, while the six-character
literal text ``\\u0000`` is ordinary text and is stored unchanged.

Nothing is ever stripped or replaced. A value that cannot be represented is
stored as SQL NULL in a *projection* column, the owning row records the column
name in ``unrepresentable_columns``, and the exact original bytes remain in
``import_artifact``. Required key columns are never nulled: a batch whose keys
cannot be represented is rejected.
"""

from __future__ import annotations

from typing import Any, cast


def representable(value: Any) -> bool:
    """True if every string (including object keys) is storable in text/JSONB."""
    if isinstance(value, str):
        return "\x00" not in value and _utf8_encodable(value)
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        return all(representable(k) and representable(v) for k, v in mapping.items())
    if isinstance(value, list | tuple):
        return all(representable(v) for v in cast(list[Any], value))
    return True


def _utf8_encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


class Projection:
    """Collects projected columns of one row and the names of those that failed."""

    def __init__(self) -> None:
        self.unrepresentable: list[str] = []

    def column(self, name: str, value: Any) -> Any:
        """The value for a projection column, or None (SQL NULL) if unrepresentable.

        A JSON null in the source is passed through as Python None only for
        columns whose SQL NULL meaning is fixed by the row's shape (see schema).
        """
        if representable(value):
            return value
        self.unrepresentable.append(name)
        return None

    @property
    def complete(self) -> bool:
        return not self.unrepresentable

    def flags(self) -> dict[str, Any]:
        return {
            "projection_complete": self.complete,
            "unrepresentable_columns": list(self.unrepresentable),
        }
