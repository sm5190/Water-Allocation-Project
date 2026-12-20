"""Import orchestration and deterministic artifact writing.

Output layout::

    OUT/deterministic/   byte-reproducible data artifacts (same inputs -> same bytes)
        manifest.json  staged.jsonl  quarantine.jsonl  profile.json
        crosswalk_proposed.csv  artifacts.sha256
    OUT/operational/     run logs with timestamps, durations and command lines

Operational metadata never enters the deterministic directory.
"""

from __future__ import annotations

import json
import platform
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from water_alloc import __version__
from water_alloc.canonical import canonical_json, pretty_json, sha256_bytes
from water_alloc.contracts.model import CONTRACT, Contract, Kind
from water_alloc.contracts.validation import (
    Mode,
    apply_batch_checks,
    make_issue,
    validate_date_format,
)
from water_alloc.identity import import_batch_id
from water_alloc.legacy_import.crosswalk import build_crosswalk, render_crosswalk
from water_alloc.legacy_import.integrity import (
    ARTIFACT_NAMES,
    DETERMINISTIC,
    OPERATIONAL,
    PipelineError,
    StagingIntegrityError,
    verify_staging,
)
from water_alloc.legacy_import.profile import build_profile
from water_alloc.legacy_import.reader import (
    EncodingRejectedError,
    normalize_encoding_name,
    read_csv_bytes,
)
from water_alloc.legacy_import.stager import (
    FileResult,
    InputSpec,
    stage_file,
)

__all__ = [
    "ARTIFACT_NAMES",
    "DETERMINISTIC",
    "OPERATIONAL",
    "InputError",
    "OutputConflictError",
    "PipelineError",
    "StagingIntegrityError",
    "build_artifacts",
    "load_records",
    "run_import",
    "stage_inputs",
    "verify_staging",
]


class InputError(PipelineError):
    pass


class OutputConflictError(PipelineError):
    pass


@dataclass(frozen=True)
class ImportOutcome:
    batch_id: str
    status: str  # "written" | "identical_rerun"
    out_dir: Path
    counts: dict[str, int]
    rejected_inputs: list[dict[str, str]]


def _jsonl(records: list[dict[str, Any]]) -> bytes:
    return "".join(canonical_json(r) + "\n" for r in records).encode("utf-8")


def stage_inputs(
    specs: Sequence[InputSpec], mode: Mode, contract: Contract = CONTRACT
) -> tuple[list[FileResult], list[dict[str, Any]], list[dict[str, str]]]:
    """Read and stage every input. Returns (results, records, rejected_inputs)."""
    sheets = [spec.sheet for spec in specs]
    duplicated = sorted({s for s in sheets if sheets.count(s) > 1})
    if duplicated:
        raise InputError(f"sheet names must be unique within a batch: {duplicated}")

    candidates: list[tuple[InputSpec, bytes, str]] = []
    for spec in specs:
        if not spec.path.is_file():
            raise InputError(f"input file not found: {spec.path}")
        if spec.date_format is not None:
            try:
                validate_date_format(spec.date_format)
            except ValueError as exc:
                raise InputError(f"{spec.sheet}: {exc}") from exc
        data = spec.path.read_bytes()
        candidates.append((spec, data, sha256_bytes(data)))
    loaded, rejected = _resolve_duplicates(candidates)

    results: list[FileResult] = []
    for spec, data in sorted(loaded, key=lambda item: (item[0].kind.value, item[0].sheet)):
        try:
            decoded = read_csv_bytes(data, spec.encoding)
        except EncodingRejectedError as exc:
            raise InputError(f"{spec.sheet}: {exc}") from exc
        results.append(stage_file(spec, decoded, mode, contract))

    records = [record for result in results for record in result.records]
    apply_batch_checks(records, mode)
    return results, records, rejected


def _resolve_duplicates(
    candidates: list[tuple[InputSpec, bytes, str]],
) -> tuple[list[tuple[InputSpec, bytes]], list[dict[str, str]]]:
    """Duplicate-content policy, independent of argument order.

    Byte-identical files declared with the same kind, encoding and date format
    are one input: the copy with the lexicographically smallest sheet name is
    kept and the others are recorded as rejected with their provenance. The
    same bytes declared with a different kind, encoding or date format are a
    conflict, because the batch would depend on which reading wins; the whole
    import is refused.
    """
    by_digest: dict[str, list[tuple[InputSpec, bytes]]] = {}
    for spec, data, digest in candidates:
        by_digest.setdefault(digest, []).append((spec, data))
    loaded: list[tuple[InputSpec, bytes]] = []
    rejected: list[dict[str, str]] = []
    for digest, group in sorted(by_digest.items()):
        readings = {(s.kind.value, s.encoding, s.date_format or "") for s, _ in group}
        if len(readings) > 1:
            sheets = sorted(s.sheet for s, _ in group)
            raise InputError(
                f"identical file content declared differently (kind, encoding or date format) "
                f"for sheets {sheets}; declare it once"
            )
        group.sort(key=lambda item: item[0].sheet)
        kept = group[0][0]
        loaded.append(group[0])
        rejected.extend(
            {
                "sheet": spec.sheet,
                "sha256": digest,
                "reason": f"duplicate of {kept.sheet}",
                "kind": spec.kind.value,
                "file_name": spec.path.name,
                "size_bytes": str(len(data)),
                "encoding": spec.encoding,
                "date_format": spec.date_format or "",
            }
            for spec, data in group[1:]
        )
    rejected.sort(key=lambda item: item["sheet"])
    return loaded, rejected


def build_artifacts(
    specs: Sequence[InputSpec], contract: Contract = CONTRACT
) -> tuple[str, dict[str, bytes], dict[str, Any], list[dict[str, str]]]:
    results, records, provenance = stage_inputs(specs, "legacy", contract)
    rejected = [{key: item[key] for key in ("sheet", "sha256", "reason")} for item in provenance]
    inputs: list[dict[str, str]] = []
    for r in results:
        item = {
            "kind": r.spec.kind.value,
            "sheet": r.spec.sheet,
            "sha256": r.decoded.sha256,
            "encoding": r.decoded.encoding_declared,
        }
        if r.spec.date_format is not None:
            # Part of the batch identity: it changes how dates are normalized.
            item["date_format"] = r.spec.date_format
        inputs.append(item)
    batch = import_batch_id(inputs, contract.sha256)
    for record in records:
        record["import_batch_id"] = batch

    staged = [r for r in records if r["disposition"] == "staged"]
    quarantined = [r for r in records if r["disposition"] == "quarantined"]
    profile = build_profile(batch, contract.version, results, records)
    artifacts: dict[str, bytes] = {
        "staged.jsonl": _jsonl(staged),
        "quarantine.jsonl": _jsonl(quarantined),
        "profile.json": pretty_json(profile).encode("utf-8"),
        "crosswalk_proposed.csv": render_crosswalk(build_crosswalk(records)),
    }
    counts = {
        "files": len(results),
        "staged": len(staged),
        "quarantined": len(quarantined),
        "empty_padding": sum(len(r.padding_ordinals) for r in results),
    }
    manifest = {
        "schema": "water_alloc.import_manifest/1",
        "import_batch_id": batch,
        "tool_version": __version__,
        "contract_version": contract.version,
        "contract_sha256": contract.sha256,
        "mode": "legacy",
        "inputs": [
            {
                **item,
                "file_name": r.spec.path.name,
                "size_bytes": r.decoded.size,
                "encoding_used": r.decoded.encoding_used,
            }
            for item, r in zip(inputs, results, strict=True)
        ],
        "rejected_inputs": provenance,
        "counts": counts,
        "artifacts": {name: sha256_bytes(data) for name, data in sorted(artifacts.items())},
        "persistent_rule_uuids_minted": False,
        "crosswalk_applied": False,
    }
    artifacts["manifest.json"] = pretty_json(manifest).encode("utf-8")
    digest_lines = "".join(f"{sha256_bytes(artifacts[name])}  {name}\n" for name in ARTIFACT_NAMES)
    artifacts["artifacts.sha256"] = digest_lines.encode("utf-8")
    return batch, artifacts, counts, rejected


def _existing_batch(det_dir: Path) -> str | None:
    manifest = det_dir / "manifest.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise OutputConflictError(f"{manifest} exists but is unreadable; not overwriting") from exc
    batch = cast(dict[str, Any], data).get("import_batch_id") if isinstance(data, dict) else None
    if not isinstance(batch, str):
        raise OutputConflictError(f"{manifest} exists but has no batch ID; not overwriting")
    return batch


def run_import(
    specs: Sequence[InputSpec],
    out_dir: Path,
    argv: Sequence[str] = (),
    overwrite: bool = False,
    contract: Contract = CONTRACT,
) -> ImportOutcome:
    started = datetime.now(UTC)
    clock = time.perf_counter()
    batch, artifacts, counts, rejected = build_artifacts(specs, contract)
    det_dir = out_dir / DETERMINISTIC
    existing = _existing_batch(det_dir)

    status = "written"
    if existing is not None:
        same_bytes = all(
            (det_dir / name).is_file() and (det_dir / name).read_bytes() == data
            for name, data in artifacts.items()
        )
        if existing == batch and same_bytes:
            status = "identical_rerun"
        elif not overwrite:
            raise OutputConflictError(
                f"{det_dir} already holds batch {existing}"
                + (" with different artifact bytes" if existing == batch else "")
                + "; choose a new --out directory or pass --overwrite"
            )
    elif det_dir.exists() and any(det_dir.iterdir()):
        raise OutputConflictError(f"{det_dir} is not empty and has no manifest")

    if status == "written":
        det_dir.mkdir(parents=True, exist_ok=True)
        for name, data in artifacts.items():
            temporary = det_dir / f".{name}.tmp"
            temporary.write_bytes(data)
            temporary.replace(det_dir / name)

    finished = datetime.now(UTC)
    op_dir = out_dir / OPERATIONAL
    op_dir.mkdir(parents=True, exist_ok=True)
    log = {
        "import_batch_id": batch,
        "status": status,
        "started_at_utc": started.isoformat(),
        "finished_at_utc": finished.isoformat(),
        "duration_seconds": round(time.perf_counter() - clock, 3),
        "argv": list(argv),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "tool_version": __version__,
        "counts": counts,
    }
    stamp = started.strftime("%Y%m%dT%H%M%S%fZ")
    (op_dir / f"run-{stamp}-{batch[:8]}.json").write_bytes(pretty_json(log).encode("utf-8"))
    return ImportOutcome(batch, status, out_dir, counts, rejected)


def load_records(staging_dir: Path, include_quarantine: bool = False) -> list[dict[str, Any]]:
    """Load staged (and optionally quarantined) records after verifying integrity.

    Raises StagingIntegrityError if any artifact is missing, modified,
    truncated, malformed or inconsistent with the manifest.
    """
    snapshot = verify_staging(staging_dir)
    return snapshot.staged + (snapshot.quarantined if include_quarantine else [])


@dataclass(frozen=True)
class Page:
    records: list[dict[str, Any]]
    next_cursor: str | None


def read_page(records: Sequence[dict[str, Any]], page_size: int, cursor: str | None = None) -> Page:
    """Cursor pagination over an immutable staging snapshot (record order is fixed)."""
    if page_size < 1:
        raise ValueError("page_size must be positive")
    start = 0
    if cursor is not None:
        prefix, _, value = cursor.partition(":")
        if prefix != "o" or not value.isdigit():
            raise ValueError(f"invalid cursor {cursor!r}")
        start = int(value)
    chunk = list(records[start : start + page_size])
    end = start + len(chunk)
    return Page(chunk, f"o:{end}" if end < len(records) else None)


def validate_file(kind: Kind, path: Path, encoding: str = "auto") -> dict[str, Any]:
    """Strict validation of one newly generated export. Writes nothing."""
    spec = InputSpec(
        kind=kind, sheet=path.name, path=path, encoding=normalize_encoding_name(encoding)
    )
    try:
        results, records, _ = stage_inputs([spec], "strict")
    except InputError as exc:
        issue = make_issue("encoding_rejected", "strict", None, str(exc))
        return {
            "file": str(path),
            "kind": kind.value,
            "valid": False,
            "file_issues": [issue.to_json()],
        }
    result = results[0]
    file_issues = [i.to_json() for i in result.file_issues]
    record_errors = [
        {"ordinal": r["ordinal"], **issue}
        for r in records
        for issue in r["issues"]
        if issue["severity"] == "error"
    ]
    warnings = sum(1 for r in records for i in r["issues"] if i["severity"] == "warning")
    file_errors = [i for i in file_issues if i["severity"] == "error"]
    return {
        "file": str(path),
        "kind": kind.value,
        "sha256": result.decoded.sha256,
        "encoding_used": result.decoded.encoding_used,
        "records": len(records),
        "empty_padding": len(result.padding_ordinals),
        "valid": not file_errors and not record_errors,
        "file_issues": file_issues,
        "record_errors": record_errors,
        "record_warning_count": warnings,
    }
