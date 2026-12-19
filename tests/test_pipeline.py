"""Deterministic artifacts, duplicate/identical reruns and modified-file reconciliation."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest

from water_alloc.contracts.model import Kind
from water_alloc.legacy_import.pipeline import (
    DETERMINISTIC,
    OPERATIONAL,
    InputError,
    OutputConflictError,
    build_artifacts,
    load_records,
    run_import,
)
from water_alloc.legacy_import.reconcile import reconcile
from water_alloc.legacy_import.stager import InputSpec

from synthetic import rule_row, rules_csv, write_demo_inputs


def demo_specs(directory: Path) -> list[InputSpec]:
    paths = write_demo_inputs(directory)
    return [
        InputSpec(Kind.RULE_REGISTER, "Register A", paths["register_a"]),
        InputSpec(Kind.RULE_REGISTER, "Register B", paths["register_b"], "cp1252"),
        InputSpec(Kind.SEARCH_LOG, "Search Log", paths["search_log"]),
        InputSpec(Kind.HISTORICAL_SOURCE_LOG, "Historical Log", paths["historical"]),
    ]


def det_bytes(out: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted((out / DETERMINISTIC).iterdir())}


def test_repeated_imports_produce_identical_deterministic_artifacts(tmp_path: Path) -> None:
    specs = demo_specs(tmp_path / "in")
    first = run_import(specs, tmp_path / "out1", ["walloc", "import"])
    second = run_import(list(reversed(specs)), tmp_path / "out2", ["walloc", "import", "again"])
    assert first.batch_id == second.batch_id  # independent of argument order
    assert det_bytes(tmp_path / "out1") == det_bytes(tmp_path / "out2")
    ops1 = list((tmp_path / "out1" / OPERATIONAL).iterdir())
    assert len(ops1) == 1
    log = json.loads(ops1[0].read_text(encoding="utf-8"))
    assert {"started_at_utc", "duration_seconds", "argv"} <= set(log)
    for data in det_bytes(tmp_path / "out1").values():
        assert b"started_at" not in data and b"duration" not in data


def test_identical_rerun_is_detected_and_leaves_artifacts_untouched(tmp_path: Path) -> None:
    specs = demo_specs(tmp_path / "in")
    out = tmp_path / "out"
    assert run_import(specs, out).status == "written"
    before = {p.name: p.stat().st_mtime_ns for p in (out / DETERMINISTIC).iterdir()}
    again = run_import(specs, out)
    assert again.status == "identical_rerun"
    after = {p.name: p.stat().st_mtime_ns for p in (out / DETERMINISTIC).iterdir()}
    assert before == after
    assert len(list((out / OPERATIONAL).iterdir())) == 2


def test_duplicate_file_in_one_batch_is_rejected_not_double_counted(tmp_path: Path) -> None:
    data = rules_csv([rule_row()])
    (tmp_path / "a.csv").write_bytes(data)
    (tmp_path / "copy_of_a.csv").write_bytes(data)
    batch, artifacts, counts, rejected = build_artifacts(
        [
            InputSpec(Kind.RULE_REGISTER, "Register 1", tmp_path / "a.csv"),
            InputSpec(Kind.RULE_REGISTER, "Register 1 copy", tmp_path / "copy_of_a.csv"),
        ]
    )
    assert counts["staged"] == 1
    assert rejected == [
        {
            "sheet": "Register 1 copy",
            "sha256": rejected[0]["sha256"],
            "reason": "duplicate of Register 1",
        }
    ]
    assert b"Register 1 copy" in artifacts["manifest.json"]
    assert batch


def test_different_batch_in_same_output_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_bytes(rules_csv([rule_row()]))
    (tmp_path / "b.csv").write_bytes(rules_csv([rule_row(**{"Rule ID": "2"})]))
    out = tmp_path / "out"
    run_import([InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "a.csv")], out)
    with pytest.raises(OutputConflictError):
        run_import([InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "b.csv")], out)
    replaced = run_import(
        [InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "b.csv")], out, overwrite=True
    )
    assert replaced.status == "written"


def test_duplicate_sheet_names_and_missing_files_are_input_errors(tmp_path: Path) -> None:
    (tmp_path / "a.csv").write_bytes(rules_csv([rule_row()]))
    (tmp_path / "b.csv").write_bytes(rules_csv([rule_row(**{"Rule ID": "2"})]))
    with pytest.raises(InputError, match="unique"):
        build_artifacts(
            [
                InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "a.csv"),
                InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "b.csv"),
            ]
        )
    with pytest.raises(InputError, match="not found"):
        build_artifacts([InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "missing.csv")])


def test_undeclared_windows_1252_fails_loudly(tmp_path: Path) -> None:
    (tmp_path / "w.csv").write_bytes(
        rules_csv([rule_row(**{"Area Name": "Júcar"})], encoding="cp1252")
    )
    with pytest.raises(InputError, match="cp1252"):
        build_artifacts([InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "w.csv")])


def test_staged_and_quarantine_artifacts_together_account_for_every_record(tmp_path: Path) -> None:
    out = tmp_path / "out"
    outcome = run_import(demo_specs(tmp_path / "in"), out)
    staged = load_records(out)
    everything = load_records(out, include_quarantine=True)
    assert len(staged) == outcome.counts["staged"]
    assert len(everything) == outcome.counts["staged"] + outcome.counts["quarantined"]
    profile = json.loads((out / DETERMINISTIC / "profile.json").read_text(encoding="utf-8"))
    for entry in profile["files"]:
        counts = entry["counts"]
        assert counts["physical_records_including_header"] == (
            1 + counts["empty_padding"] + counts["staged"] + counts["quarantined"]
        )
    manifest = json.loads((out / DETERMINISTIC / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["persistent_rule_uuids_minted"] is False
    assert manifest["crosswalk_applied"] is False


def test_crosswalk_proposes_without_applying(tmp_path: Path) -> None:
    out = tmp_path / "out"
    run_import(demo_specs(tmp_path / "in"), out)
    text = (out / DETERMINISTIC / "crosswalk_proposed.csv").read_bytes().decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(text, newline="")))
    classes = {(r["sheet"], r["workbook_rule_id"]): r["rule_id_class"] for r in rows}
    assert classes[("Register A", "5")] == "within_and_cross"
    assert classes[("Register B", "5")] == "cross_sheet_collision"
    assert classes[("Register A", "1")] == "unique"
    assert all(r["persistent_rule_uuid"] == "" for r in rows)
    assert any(r["proposed_action"].startswith("resolve quarantine") for r in rows)


def test_modified_file_reimport_is_reconciled_without_merging(tmp_path: Path) -> None:
    base = [rule_row(**{"Rule ID": str(i)}) for i in range(1, 5)]
    edited = [dict(row) for row in base]
    edited[1]["Exact Original-Language Evidence"] = "Texto corregido (synthetic)."
    del edited[3]  # removed
    edited.append(rule_row(**{"Rule ID": "9"}))  # added
    edited.insert(0, edited.pop(2))  # row 3 moved to the top, otherwise unchanged
    (tmp_path / "v1.csv").write_bytes(rules_csv(base))
    (tmp_path / "v2.csv").write_bytes(rules_csv(edited))
    old = run_import(
        [InputSpec(Kind.RULE_REGISTER, "Register 1", tmp_path / "v1.csv")], tmp_path / "o1"
    )
    new = run_import(
        [InputSpec(Kind.RULE_REGISTER, "Register 1", tmp_path / "v2.csv")], tmp_path / "o2"
    )
    assert old.batch_id != new.batch_id
    old_records = load_records(tmp_path / "o1", include_quarantine=True)
    new_records = load_records(tmp_path / "o2", include_quarantine=True)
    assert not {r["import_record_id"] for r in old_records} & {
        r["import_record_id"] for r in new_records
    }

    result = reconcile(old_records, new_records, old.batch_id, new.batch_id)
    assert result["applied"] is False
    assert result["summary"] == {"unchanged": 2, "modified": 1, "added": 1, "removed": 1}
    modified = next(e for e in result["entries"] if e["class"] == "modified")
    assert modified["changed_fields"] == ["Exact Original-Language Evidence"]
    assert "never auto-merge" in modified["proposed_action"]


def test_reconcile_reports_ambiguous_legacy_keys(tmp_path: Path) -> None:
    # Two rows share Rule ID 3 in both versions and both change: no safe pairing exists.
    old_rows = [rule_row(**{"Rule ID": "3", "Allocative Value": v}) for v in ("5%", "6%")]
    new_rows = [rule_row(**{"Rule ID": "3", "Allocative Value": v}) for v in ("7%", "8%")]
    (tmp_path / "v1.csv").write_bytes(rules_csv(old_rows))
    (tmp_path / "v2.csv").write_bytes(rules_csv(new_rows))
    a = run_import([InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "v1.csv")], tmp_path / "o1")
    b = run_import([InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "v2.csv")], tmp_path / "o2")
    result = reconcile(
        load_records(tmp_path / "o1", True),
        load_records(tmp_path / "o2", True),
        a.batch_id,
        b.batch_id,
    )
    assert result["summary"] == {"ambiguous": 4}
    assert all(e["proposed_action"].startswith("PM review") for e in result["entries"])


def test_declared_legacy_date_format_end_to_end(tmp_path: Path) -> None:
    from water_alloc.export.csv_writer import ExportBlockedError, export_records

    rows = [
        rule_row(**{"Rule ID": "1", "Entry Date": "9/28/2026"}),
        rule_row(**{"Rule ID": "2", "Entry Date": "28/9/2026"}),  # not month-first
        rule_row(**{"Rule ID": "3", "Water Source": "Acequia tradicional"}),
    ]
    (tmp_path / "r.csv").write_bytes(rules_csv(rows))
    plain = build_artifacts([InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "r.csv")])
    declared = build_artifacts(
        [InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "r.csv", date_format="%m/%d/%Y")]
    )
    assert plain[0] != declared[0]  # the declared format is part of the batch identity
    assert plain[2]["staged"] == 1 and plain[2]["quarantined"] == 2
    assert declared[2]["staged"] == 2 and declared[2]["quarantined"] == 1

    out = tmp_path / "out"
    run_import(
        [InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "r.csv", date_format="%m/%d/%Y")], out
    )
    manifest = json.loads((out / DETERMINISTIC / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["inputs"][0]["date_format"] == "%m/%d/%Y"
    records = {r["fields"]["Rule ID"]: r for r in load_records(out, include_quarantine=True)}
    first = records["1"]
    assert first["fields"]["Entry Date"] == "9/28/2026"
    assert first["normalized"]["Entry Date"] == "2026-09-28"
    assert records["2"]["disposition"] == "quarantined"
    assert "Entry Date" not in records["2"]["normalized"]
    assert records["3"]["disposition"] == "staged"
    assert records["3"]["fields"]["Water Source"] == "Acequia tradicional"

    staged = load_records(out)
    with pytest.raises(ExportBlockedError) as blocked:
        export_records(Kind.RULE_REGISTER, staged)
    assert {e["code"] for e in blocked.value.report["strict_errors"]} == {
        "date_non_iso",
        "vocab_unknown",
    }
    snapshot, _ = export_records(Kind.RULE_REGISTER, staged, legacy_snapshot=True)
    assert b"9/28/2026" in snapshot and b"2026-09-28" not in snapshot


def test_unsupported_declared_date_format_is_an_input_error(tmp_path: Path) -> None:
    (tmp_path / "r.csv").write_bytes(rules_csv([rule_row()]))
    with pytest.raises(InputError, match="unsupported legacy date format"):
        build_artifacts(
            [InputSpec(Kind.RULE_REGISTER, "R", tmp_path / "r.csv", date_format="%d %B")]
        )
