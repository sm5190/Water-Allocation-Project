"""Turn decoded CSV records into staged or quarantined import records.

Nothing is discarded: every physical record is either empty padding (counted
with its ordinal), a staged record, or a quarantined record that keeps its raw
cells (or, for a malformed fragment, its raw text).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from water_alloc.canonical import canonical_json, sha256_text
from water_alloc.contracts.model import CONTRACT, Contract, Kind
from water_alloc.contracts.validation import (
    Issue,
    Mode,
    is_formula_like,
    make_issue,
    validate_record,
)
from water_alloc.identity import import_record_id
from water_alloc.legacy_import.reader import DecodedFile, RawRecord

RECORD_SCHEMA = "water_alloc.import_record/1"

LEGACY_KEY_FIELDS: dict[Kind, tuple[str, ...]] = {
    Kind.RULE_REGISTER: ("Rule ID", "Provision ID", "Country"),
    Kind.SEARCH_LOG: ("Country", "Assigned Jurisdiction"),
    Kind.HISTORICAL_SOURCE_LOG: ("Country", "Exact Document Title"),
}


@dataclass(frozen=True)
class InputSpec:
    kind: Kind
    sheet: str
    path: Path
    encoding: str = "auto"
    # Declared legacy date format (e.g. "%m/%d/%Y"); None means ISO only, no guessing.
    date_format: str | None = None


@dataclass
class HeaderMap:
    positions: dict[str, int]  # contract field -> column position
    extras: dict[int, str]  # column position -> label for unexpected columns
    issues: list[Issue]
    best_kind: Kind


@dataclass
class FileResult:
    spec: InputSpec
    decoded: DecodedFile
    header: HeaderMap | None
    records: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    padding_ordinals: list[int] = field(default_factory=list[int])
    file_issues: list[Issue] = field(default_factory=list[Issue])


def _norm_header(label: str) -> str:
    return " ".join(label.split())


def map_header(
    kind: Kind, cells: list[str], mode: Mode, contract: Contract = CONTRACT
) -> HeaderMap:
    canonical = contract.headers(kind)
    by_norm = {_norm_header(name): name for name in canonical}
    aliases = {_norm_header(a): t for a, t in contract.header_aliases(kind).items()}
    by_fold = {_norm_header(name).casefold(): name for name in canonical}
    positions: dict[str, int] = {}
    extras: dict[int, str] = {}
    issues: list[Issue] = []

    for index, label in enumerate(cells):
        norm = _norm_header(label)
        target: str | None = None
        if label in canonical:
            target = label
        elif norm in by_norm:
            target = by_norm[norm]
            detail = f"column {index + 1} header {label!r} differs only by whitespace"
            issues.append(make_issue("header_whitespace", mode, target, detail))
        elif norm in aliases:
            target = aliases[norm]
            detail = f"column {index + 1} header {label!r} is a known alias of {target!r}"
            issues.append(make_issue("header_alias_used", mode, target, detail))
        elif norm.casefold() in by_fold:
            target = by_fold[norm.casefold()]
            detail = f"column {index + 1} header {label!r} differs from {target!r} by case"
            issues.append(make_issue("header_case_variant", mode, target, detail))

        if target is not None and target in positions:
            detail = f"{target!r} appears more than once; column {index + 1} kept as extra"
            issues.append(make_issue("header_duplicate_column", mode, target, detail))
            target = None
        if target is None:
            extras[index] = label if label.strip() else f"__column_{index + 1}"
        else:
            positions[target] = index

    for name in canonical:
        if name not in positions:
            issues.append(make_issue("header_missing_column", mode, name, "column absent"))
    present = [name for name in canonical if name in positions]
    if [name for name, _ in sorted(positions.items(), key=lambda item: item[1])] != present:
        issues.append(make_issue("header_order_differs", mode, None, "columns mapped by name"))

    scores = {
        other: sum(
            1 for c in cells if _norm_header(c) in map(_norm_header, contract.headers(other))
        )
        for other in Kind
    }
    best = max(Kind, key=lambda k: (scores[k], k is kind))
    return HeaderMap(positions=positions, extras=extras, issues=issues, best_kind=best)


def _location(raw: RawRecord) -> dict[str, int]:
    return {
        "byte_start": raw.byte_start,
        "byte_end": raw.byte_end,
        "line_start": raw.line_start,
        "line_end": raw.line_end,
    }


def _base_record(spec: InputSpec, decoded: DecodedFile, raw: RawRecord) -> dict[str, Any]:
    return {
        "schema": RECORD_SCHEMA,
        "kind": spec.kind.value,
        "sheet": spec.sheet,
        "source_file_sha256": decoded.sha256,
        "ordinal": raw.index,
        "import_record_id": import_record_id(decoded.sha256, spec.sheet, raw.index),
        "location": _location(raw),
        "record_sha256": raw.record_sha256,
    }


def stage_file(
    spec: InputSpec, decoded: DecodedFile, mode: Mode, contract: Contract = CONTRACT
) -> FileResult:
    result = FileResult(spec=spec, decoded=decoded, header=None)
    for note in decoded.notes:
        result.file_issues.append(make_issue(note.code, mode, None, note.detail))
    if not decoded.records or decoded.records[0].cells is None:
        result.file_issues.append(make_issue("no_header", mode, None, "no parsable header record"))
        data_records = decoded.records[1:] if decoded.records else []
        for raw in data_records:
            result.records.append(_fragment(spec, decoded, raw, mode, "file has no header"))
        return result

    header_cells = decoded.records[0].cells
    header = map_header(spec.kind, header_cells, mode, contract)
    result.header = header
    result.file_issues.extend(header.issues)
    mismatch = header.best_kind is not spec.kind
    if mismatch:
        detail = (
            f"declared {spec.kind.value} but the header matches {header.best_kind.value}; "
            "no record from this file enters the declared processing path"
        )
        result.file_issues.append(make_issue("kind_header_mismatch", mode, None, detail))
    for position, label in sorted(header.extras.items()):
        detail = f"column {position + 1} {label!r} is not in the contract; values preserved"
        result.file_issues.append(make_issue("unexpected_column", mode, label, detail))

    for raw in decoded.records[1:]:
        if raw.cells is None:
            result.records.append(_fragment(spec, decoded, raw, mode, raw.error or "parse error"))
            continue
        if all(cell == "" for cell in raw.cells):
            result.padding_ordinals.append(raw.index)
            continue
        result.records.append(
            _record(
                spec, decoded, raw, raw.cells, header, len(header_cells), mode, mismatch, contract
            )
        )
    return result


def _fragment(
    spec: InputSpec, decoded: DecodedFile, raw: RawRecord, mode: Mode, reason: str
) -> dict[str, Any]:
    record = _base_record(spec, decoded, raw)
    issue = make_issue("csv_parse_error", mode, None, reason)
    record.update(
        {
            "raw_cells": None,
            "raw_text": raw.text,
            "fields": None,
            "extra": {},
            "normalized": {},
            "issues": [issue.to_json()],
            "legacy_keys": None,
            "content_sha256": None,
            "disposition": "quarantined",
        }
    )
    if spec.kind is Kind.RULE_REGISTER:
        record["persistent_rule_uuid"] = None
    return record


def _record(
    spec: InputSpec,
    decoded: DecodedFile,
    raw: RawRecord,
    cells: list[str],
    header: HeaderMap,
    width: int,
    mode: Mode,
    kind_mismatch: bool,
    contract: Contract,
) -> dict[str, Any]:
    fields: dict[str, str | None] = {}
    for name in contract.headers(spec.kind):
        position = header.positions.get(name)
        fields[name] = cells[position] if position is not None and position < len(cells) else None
    extra: dict[str, str] = {}
    for position, label in sorted(header.extras.items()):
        if position < len(cells):
            extra[label] = cells[position]
    for position in range(width, len(cells)):
        extra[f"__overflow_{position + 1}"] = cells[position]
    issues, normalized = record_findings(
        spec.kind,
        cells,
        width,
        fields,
        extra,
        mode,
        kind_mismatch,
        contract,
        spec.date_format,
    )

    record = _base_record(spec, decoded, raw)
    key_fields = LEGACY_KEY_FIELDS[spec.kind]
    record.update(
        {
            "raw_cells": list(cells),
            "fields": fields,
            "extra": extra,
            "normalized": normalized,
            "issues": [issue.to_json() for issue in issues],
            "legacy_keys": {name: fields.get(name) for name in key_fields},
            "content_sha256": sha256_text(canonical_json({"fields": fields, "extra": extra})),
        }
    )
    if spec.kind is Kind.RULE_REGISTER:
        # Persistent identity of a logical rule is minted at M1 acceptance, never here.
        record["persistent_rule_uuid"] = None
    record["disposition"] = disposition(record)
    return record


def record_findings(
    kind: Kind,
    cells: list[str],
    width: int,
    fields: dict[str, str | None],
    extra: dict[str, str],
    mode: Mode,
    kind_mismatch: bool,
    contract: Contract = CONTRACT,
    date_format: str | None = None,
) -> tuple[list[Issue], dict[str, Any]]:
    """Per-record issues and normalized values of a parsed record, before batch checks.

    A pure function of the record's cells, mapped fields and extra values (in
    column order), the header width, the declared reading and the contract. M1
    reuses it to recompute and check the deterministic parts of a snapshot.
    """
    issues: list[Issue] = []
    if len(cells) < width:
        detail = f"{len(cells)} cells for {width} header columns; missing cells left absent"
        issues.append(make_issue("cell_count_short", mode, None, detail))
    elif len(cells) > width:
        overflow = cells[width:]
        code = "trailing_blank_cells" if all(c == "" for c in overflow) else "cell_count_long"
        detail = f"{len(cells)} cells for {width} header columns; overflow preserved in extra"
        issues.append(make_issue(code, mode, None, detail))
    for label, value in extra.items():
        if value.strip():
            if not label.startswith("__overflow_"):
                detail = "value in a column outside the contract; preserved"
                issues.append(make_issue("unexpected_column_value", mode, label, detail))
            if is_formula_like(value):
                detail = "starts like a spreadsheet expression; preserved unchanged"
                issues.append(make_issue("formula_like", mode, label, detail))

    if kind_mismatch:
        detail = f"header does not belong to {kind.value}; record not validated as one"
        issues.append(make_issue("kind_header_mismatch", mode, None, detail))
        return issues, {}
    field_issues, normalized = validate_record(kind, fields, mode, contract, date_format)
    issues.extend(field_issues)
    return issues, normalized


def disposition(record: dict[str, Any]) -> str:
    errors = any(issue["severity"] == "error" for issue in record["issues"])
    return "quarantined" if errors else "staged"
