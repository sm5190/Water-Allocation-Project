"""Classify why an incoming snapshot differs from the stored batch with the same ID.

Every variant is rejected in M1a; the class only explains the rejection.

* ``content``: a record-bearing artifact (staged.jsonl, quarantine.jsonl or
  crosswalk_proposed.csv) differs. The same logical batch produced different
  records, so tool behaviour changed under an unchanged batch ID.
* ``provenance_only``: the record-bearing artifacts are byte-identical *and*
  every difference in manifest.json and profile.json is at an allowlisted path
  (file names and the tool version), *and* the bytes of both are exactly the
  canonical rendering of their parsed values. Equal records alone never prove
  a provenance-only change.
* ``unclassified``: anything else, including any non-allowlisted metadata
  difference, unparseable stored artifacts or a byte-only difference.

Reported paths are redacted: object keys that are not schema-like names (for
example sheet labels or countries used as keys) are shown as ``*``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, cast

from water_alloc.canonical import pretty_json

RECORD_ARTIFACTS = ("staged.jsonl", "quarantine.jsonl", "crosswalk_proposed.csv")
DERIVED = ("artifacts.sha256",)

# (artifact, path pattern). "#" matches a list index.
PROVENANCE_ALLOWLIST: tuple[tuple[str, str], ...] = (
    ("manifest.json", "tool_version"),
    ("manifest.json", "inputs/#/file_name"),
    ("manifest.json", "rejected_inputs/#/file_name"),
    ("manifest.json", "artifacts/profile.json"),
    ("profile.json", "files/#/file_name"),
)
_SCHEMA_KEY = re.compile(r"^[a-z_][a-z0-9_.]*$")


def _diff(a: Any, b: Any, path: str, out: list[str]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        left, right = cast(dict[str, Any], a), cast(dict[str, Any], b)
        for key in sorted(set(left) | set(right)):
            label = key if _SCHEMA_KEY.match(key) else "*"
            child = f"{path}/{label}" if path else label
            if key not in left or key not in right:
                out.append(child + " (added or removed)")
            else:
                _diff(left[key], right[key], child, out)
        return
    if isinstance(a, list) and isinstance(b, list):
        left_list, right_list = cast(list[Any], a), cast(list[Any], b)
        if len(left_list) != len(right_list):
            out.append(f"{path} (length)")
            return
        for i, (x, y) in enumerate(zip(left_list, right_list, strict=True)):
            _diff(x, y, f"{path}/{i}", out)
        return
    if a != b or type(a) is not type(b):  # pyright: ignore[reportUnknownArgumentType]
        out.append(path)


def _allowlisted(artifact: str, path: str) -> bool:
    generic = re.sub(r"/\d+(?=/|$)", "/#", path)
    return (artifact, generic) in PROVENANCE_ALLOWLIST


def _parse_canonical(data: bytes) -> Any:
    value = json.loads(data.decode("utf-8"))
    if pretty_json(value).encode("utf-8") != data:
        raise ValueError("not canonical")
    return value


def classify_conflict(
    stored: Mapping[str, bytes], incoming: Mapping[str, bytes]
) -> tuple[str, list[str]]:
    """Return (class, redacted difference paths)."""
    differing = sorted(name for name in incoming if stored.get(name) != incoming[name])
    content = [name for name in differing if name in RECORD_ARTIFACTS]
    if content:
        return "content", content
    paths: list[str] = []
    unclassified = False
    for name in ("manifest.json", "profile.json"):
        if name not in differing:
            continue
        try:
            before = _parse_canonical(stored[name])
            after = _parse_canonical(incoming[name])
        except (KeyError, UnicodeDecodeError, ValueError):
            paths.append(f"{name} (not canonical JSON)")
            unclassified = True
            continue
        found: list[str] = []
        _diff(before, after, "", found)
        if not found:
            paths.append(f"{name} (byte-only difference)")
            unclassified = True
        for path in found:
            paths.append(f"{name}:{path}")
            if not _allowlisted(name, path):
                unclassified = True
    unexpected = [n for n in differing if n not in ("manifest.json", "profile.json", *DERIVED)]
    if unexpected:
        paths.extend(f"{n} (differs)" for n in unexpected)
        unclassified = True
    if not paths:
        return "unclassified", [f"{n} (differs)" for n in differing]
    return ("unclassified" if unclassified else "provenance_only"), paths
