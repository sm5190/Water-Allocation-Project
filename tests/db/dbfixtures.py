"""Synthetic staging snapshots for M1a tests. Fictional data only."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from water_alloc.canonical import canonical_json, pretty_json, sha256_bytes
from water_alloc.contracts.model import Kind
from water_alloc.legacy_import.integrity import (
    ARTIFACT_NAMES,
    CHECKSUM_FILE,
    DETERMINISTIC,
    VerifiedStaging,
    parse_jsonl,
    verify_staging_full,
)
from water_alloc.legacy_import.pipeline import run_import
from water_alloc.legacy_import.stager import InputSpec

KIT_RULES = (
    Path(__file__).resolve().parents[2] / "water-allocation-context/design/SyntheticRules.csv"
)


def derived_synthetic_rules(first_entry_date: str = "03/04/2026") -> bytes:
    """The kit's SyntheticRules.csv with the first row's Entry Date replaced.

    Row 1 then holds an ambiguous date; row 2 keeps its ISO date.
    """
    rows = list(csv.reader(io.StringIO(KIT_RULES.read_bytes().decode("utf-8"), newline="")))
    header = rows[0]
    rows[1][header.index("Entry Date")] = first_entry_date
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\r\n").writerows(rows)
    return buffer.getvalue().encode("utf-8")


def stage(
    tmp_path: Path,
    data: bytes,
    *,
    out: str,
    sheet: str = "R1",
    file_name: str = "dates_fixture.csv",
    date_format: str | None = None,
    kind: Kind = Kind.RULE_REGISTER,
    extra: Sequence[tuple[Kind, str, str, bytes]] = (),
) -> Path:
    """Run the real M0 import over synthetic bytes; return the output directory."""
    source_dir = tmp_path / f"src_{out}"
    source_dir.mkdir(parents=True, exist_ok=True)
    path = source_dir / file_name
    path.write_bytes(data)
    specs = [InputSpec(kind, sheet, path, "auto", date_format)]
    for extra_kind, extra_sheet, extra_name, extra_data in extra:
        extra_path = source_dir / extra_name
        extra_path.write_bytes(extra_data)
        specs.append(InputSpec(extra_kind, extra_sheet, extra_path))
    target = tmp_path / out
    run_import(specs, target)
    return target


def snapshot(out: Path) -> VerifiedStaging:
    return verify_staging_full(out)


def reseal(out: Path) -> None:
    """Recompute manifest digests and artifacts.sha256 after a deliberate edit, so
    the tamper reaches content checks instead of the checksum check."""
    det = out / DETERMINISTIC
    manifest = json.loads((det / "manifest.json").read_bytes())
    manifest["artifacts"] = {
        name: sha256_bytes((det / name).read_bytes())
        for name in ARTIFACT_NAMES
        if name != "manifest.json"
    }
    (det / "manifest.json").write_bytes(pretty_json(manifest).encode("utf-8"))
    lines = "".join(f"{sha256_bytes((det / n).read_bytes())}  {n}\n" for n in ARTIFACT_NAMES)
    (det / CHECKSUM_FILE).write_bytes(lines.encode("utf-8"))


def edit_jsonl(
    out: Path, name: str, change: Callable[[list[dict[str, Any]]], None], seal: bool = True
) -> None:
    path = out / DETERMINISTIC / name
    records = parse_jsonl(name, path.read_bytes())
    change(records)
    path.write_bytes("".join(canonical_json(r) + "\n" for r in records).encode("utf-8"))
    if seal:
        reseal(out)


def edit_json(
    out: Path, name: str, change: Callable[[dict[str, Any]], None], seal: bool = True
) -> None:
    path = out / DETERMINISTIC / name
    value = json.loads(path.read_bytes())
    change(value)
    path.write_bytes(pretty_json(value).encode("utf-8"))
    if seal:
        reseal(out)
