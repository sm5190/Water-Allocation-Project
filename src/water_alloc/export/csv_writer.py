"""Deterministic CSV export for the three separate workbook outputs.

* Columns come from the authoritative contract in exact order.
* Values are the raw source values; nothing is normalized or translated.
* UTF-8 (optional BOM), CRLF record terminators, minimal quoting. Embedded line
  endings inside a field are written exactly as stored.
* Formula-like cells are reported, never altered.
* A record of another kind is refused; a historical record can never reach the
  Rule Register writer.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from water_alloc.canonical import pretty_json, sha256_bytes
from water_alloc.contracts.model import CONTRACT, Contract, Kind
from water_alloc.contracts.validation import (
    apply_batch_checks,
    is_formula_like,
    is_signed_numeric,
    validate_record,
)
from water_alloc.export.publish import publish_files

BOM = "\ufeff"


class KindMismatchError(ValueError):
    """A record of one export kind was offered to another kind's writer."""


class HistoricalRecordRejectedError(KindMismatchError):
    """A Historical Source Log record was offered to the current Rule Register path."""


class UnknownSheetError(ValueError):
    """The requested sheet is not part of the import batch (for example a typo)."""


class AbsentDatasetError(ValueError):
    """The requested dataset kind was not imported in this batch at all."""


class ExportBlockedError(ValueError):
    """Strict validation failed, so no export file was written."""

    def __init__(self, message: str, report: dict[str, Any]) -> None:
        super().__init__(message)
        self.report = report


def require_kind(records: Iterable[dict[str, Any]], kind: Kind) -> None:
    for record in records:
        if record.get("kind") == kind.value:
            continue
        if kind is Kind.RULE_REGISTER and record.get("kind") == Kind.HISTORICAL_SOURCE_LOG.value:
            raise HistoricalRecordRejectedError(
                f"record {record.get('import_record_id')} is a historical document entry; "
                "historical documents are logged only and never enter the Rule Register"
            )
        raise KindMismatchError(
            f"record {record.get('import_record_id')} has kind {record.get('kind')!r}, "
            f"not {kind.value!r}"
        )


def render_csv(
    kind: Kind,
    rows: Sequence[Mapping[str, str | None]],
    bom: bool = False,
    contract: Contract = CONTRACT,
) -> bytes:
    header = contract.headers(kind)
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if row.get(name) is None else row[name] for name in header])
    text = (BOM if bom else "") + buffer.getvalue()
    return text.encode("utf-8")


def export_records(
    kind: Kind,
    records: Sequence[dict[str, Any]],
    legacy_snapshot: bool = False,
    bom: bool = False,
    contract: Contract = CONTRACT,
) -> tuple[bytes, dict[str, Any]]:
    """Return (csv_bytes, report). Raises ExportBlockedError when strict validation fails."""
    require_kind(records, kind)
    fragments = [r["import_record_id"] for r in records if r.get("fields") is None]
    if fragments:
        raise ExportBlockedError(
            "malformed fragments have no fields and cannot be exported",
            {"fragments": fragments},
        )

    strict_errors: list[dict[str, Any]] = []
    if not legacy_snapshot:
        checked: list[dict[str, Any]] = []
        for record in records:
            issues, _ = validate_record(kind, record["fields"], "strict", contract)
            checked.append(
                {
                    "kind": record["kind"],
                    "sheet": "export",
                    "import_record_id": record["import_record_id"],
                    "fields": record["fields"],
                    "issues": [i.to_json() for i in issues],
                }
            )
        apply_batch_checks(checked, "strict")
        strict_errors = [
            {"import_record_id": c["import_record_id"], **issue}
            for c in checked
            for issue in c["issues"]
            if issue["severity"] == "error"
        ]

    formula_cells = [
        {"import_record_id": r["import_record_id"], "field": name}
        for r in records
        for name, value in r["fields"].items()
        if value is not None and is_formula_like(value)
    ]
    signed_cells = [
        {"import_record_id": r["import_record_id"], "field": name}
        for r in records
        for name, value in r["fields"].items()
        if value is not None and is_signed_numeric(value)
    ]
    report: dict[str, Any] = {
        "schema": "water_alloc.export_report/1",
        "kind": kind.value,
        "rows": len(records),
        "legacy_snapshot": legacy_snapshot,
        "strict_validation": "skipped (legacy snapshot)" if legacy_snapshot else "passed",
        "bom": bom,
        "formula_like_cells": formula_cells,
        "signed_numeric_cells": signed_cells,
        "dropped_extra_columns": sorted({k for r in records for k in r.get("extra", {})}),
    }
    if strict_errors:
        report["rows"] = 0
        report["strict_validation"] = "failed"
        report["strict_errors"] = strict_errors
        raise ExportBlockedError(
            f"{len(strict_errors)} strict validation error(s); nothing written", report
        )

    data = render_csv(kind, [r["fields"] for r in records], bom=bom, contract=contract)
    report["sha256"] = sha256_bytes(data)
    return data, report


def report_path_for(path: Path) -> Path:
    return path.with_name(path.name + ".report.json")


def write_export(path: Path, data: bytes, report: dict[str, Any]) -> Path:
    """Publish the CSV and its report as a recoverable pair; returns the report path.

    See ``water_alloc.export.publish``: if either replacement fails, the
    previous pair is restored (or removed if it did not exist) and
    PublicationError is raised. This is not an atomic multi-file transaction.
    """
    report_path = report_path_for(path)
    publish_files([(path, data), (report_path, pretty_json(report).encode("utf-8"))])
    return report_path


@dataclass(frozen=True)
class ExportSelection:
    """What a request selects, before strict validation."""

    kind: Kind
    sheet: str | None
    records: list[dict[str, Any]]  # staged records to export
    excluded_quarantined: list[str]  # Import Record IDs of quarantined records not exported

    @property
    def selected(self) -> int:
        return len(self.records) + len(self.excluded_quarantined)

    def counts(self) -> dict[str, Any]:
        return {
            "scope": {"kind": self.kind.value, "sheet": self.sheet},
            "selected_records": self.selected,
            "candidate_records": len(self.records),
            "exported_records": len(self.records),
            "excluded_quarantined_records": len(self.excluded_quarantined),
            "excluded_quarantined_import_record_ids": list(self.excluded_quarantined),
        }


def select_for_export(
    staged: Sequence[dict[str, Any]],
    quarantined: Sequence[dict[str, Any]],
    kind: Kind,
    sheet: str | None,
    known_sheets: Mapping[str, str],
) -> ExportSelection:
    """Resolve a request against the manifest and count what quarantine excludes.

    Raises UnknownSheetError (sheet not in batch), AbsentDatasetError (kind not
    in batch) or KindMismatchError (sheet of another kind).
    """
    records = select_records(staged, kind, sheet, known_sheets)
    excluded = [
        r["import_record_id"]
        for r in quarantined
        if r["kind"] == kind.value and (sheet is None or r["sheet"] == sheet)
    ]
    return ExportSelection(kind, sheet, records, excluded)


def export_selection(
    selection: ExportSelection,
    legacy_snapshot: bool = False,
    bom: bool = False,
    contract: Contract = CONTRACT,
) -> tuple[bytes, dict[str, Any]]:
    """Export a selection. Quarantined records are never exported.

    Blocked (ExportBlockedError) when the selection has records but every one
    of them is quarantined, in strict and legacy-snapshot mode alike: a
    header-only file would misrepresent the dataset. A genuinely empty
    imported sheet or dataset (no records at all) exports a header-only CSV.
    """
    counts = selection.counts()
    if selection.selected and not selection.records:
        report = {
            "schema": "water_alloc.export_report/1",
            "kind": selection.kind.value,
            "legacy_snapshot": legacy_snapshot,
            "strict_validation": "not run",
            "rows": 0,
            **counts,
        }
        raise ExportBlockedError(
            f"all {selection.selected} selected record(s) are quarantined; nothing to export, "
            "nothing written",
            report,
        )
    try:
        data, report = export_records(
            selection.kind, selection.records, legacy_snapshot, bom, contract
        )
    except ExportBlockedError as exc:
        exc.report.update(counts, exported_records=0, rows=0)
        raise
    report.update(counts)
    return data, report


def select_records(
    records: Sequence[dict[str, Any]],
    kind: Kind,
    sheet: str | None = None,
    known_sheets: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Select records for an export. A named sheet must belong to the requested kind.

    ``known_sheets`` (sheet -> kind, from the import manifest) distinguishes a
    mistyped sheet (UnknownSheetError) or a kind that was never imported
    (AbsentDatasetError) from a known sheet or kind that legitimately has no
    staged records, which yields an empty selection.
    """
    if sheet is not None and known_sheets is not None:
        if sheet not in known_sheets:
            raise UnknownSheetError(
                f"sheet {sheet!r} is not in this import batch; known sheets: {sorted(known_sheets)}"
            )
        declared = known_sheets[sheet]
        if declared != kind.value:
            if kind is Kind.RULE_REGISTER and declared == Kind.HISTORICAL_SOURCE_LOG.value:
                raise HistoricalRecordRejectedError(
                    f"sheet {sheet!r} is a Historical Source Log; historical documents are "
                    "logged only and never enter the Rule Register"
                )
            raise KindMismatchError(f"sheet {sheet!r} is a {declared} sheet, not {kind.value}")
    if sheet is None and known_sheets is not None and kind.value not in known_sheets.values():
        raise AbsentDatasetError(
            f"no {kind.value} input in this import batch; imported kinds: "
            f"{sorted(set(known_sheets.values()))}"
        )
    if sheet is not None:
        chosen = [r for r in records if r["sheet"] == sheet]
        require_kind(chosen, kind)
        return chosen
    return [r for r in records if r["kind"] == kind.value]
