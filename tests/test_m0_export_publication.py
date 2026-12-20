"""Developer regression tests for M0-006 (absent kinds), M0-007 (recoverable
publication) and M0-008 (quarantined selections)."""

from __future__ import annotations

import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from water_alloc.cli import main
from water_alloc.contracts.model import Kind
from water_alloc.export.publish import PublicationError, RollbackError, publish_files
from water_alloc.legacy_import.pipeline import run_import
from water_alloc.legacy_import.stager import InputSpec

from synthetic import (
    HL,
    SL,
    csv_bytes,
    dict_rows,
    historical_row,
    rule_row,
    rules_csv,
    search_row,
)

KIND_DATA: dict[Kind, Callable[[list[int]], bytes]] = {
    Kind.RULE_REGISTER: lambda ids: rules_csv([rule_row(**{"Rule ID": str(i)}) for i in ids]),
    Kind.SEARCH_LOG: lambda ids: csv_bytes(
        SL, dict_rows(SL, [search_row(**{"Assigned Jurisdiction": f"Region {i}"}) for i in ids])
    ),
    Kind.HISTORICAL_SOURCE_LOG: lambda ids: csv_bytes(
        HL, dict_rows(HL, [historical_row(**{"Exact Document Title": f"Ley {i}"}) for i in ids])
    ),
}


def _batch(tmp_path: Path, files: dict[str, tuple[Kind, bytes]], name: str = "out") -> Path:
    specs: list[InputSpec] = []
    for sheet, (kind, data) in files.items():
        path = tmp_path / f"{name}-{sheet}.csv"
        path.write_bytes(data)
        specs.append(InputSpec(kind, sheet, path))
    out = tmp_path / name
    run_import(specs, out)
    return out


def _export(out: Path, target: Path, kind: Kind, *flags: str) -> int:
    return main(
        ["export", "--staging", str(out), "--kind", kind.value, "--out", str(target), *flags]
    )


def _seed(target: Path) -> tuple[bytes, bytes]:
    report = target.with_name(target.name + ".report.json")
    target.write_bytes(b"previous csv")
    report.write_bytes(b"previous report")
    return target.read_bytes(), report.read_bytes()


def _pair(target: Path) -> tuple[bytes, bytes]:
    return target.read_bytes(), target.with_name(target.name + ".report.json").read_bytes()


# --- M0-006 absent dataset kinds ---------------------------------------------------------


@pytest.mark.parametrize("absent", list(Kind))
def test_absent_kind_is_rejected_and_outputs_preserved(tmp_path: Path, absent: Kind) -> None:
    present = {k.value: (k, KIND_DATA[k]([1])) for k in Kind if k is not absent}
    out = _batch(tmp_path, present)
    target = tmp_path / "export.csv"
    before = _seed(target)
    assert _export(out, target, absent) == 2
    assert _pair(target) == before


@pytest.mark.parametrize("kind", list(Kind))
def test_genuinely_empty_imported_dataset_exports_header_only(tmp_path: Path, kind: Kind) -> None:
    out = _batch(tmp_path, {"Empty": (kind, KIND_DATA[kind]([]))})
    target = tmp_path / "export.csv"
    assert _export(out, target, kind) == 0
    assert target.read_bytes().count(b"\r\n") == 1
    report = json.loads(target.with_name("export.csv.report.json").read_bytes())
    assert (report["selected_records"], report["exported_records"]) == (0, 0)


def test_unknown_and_wrong_kind_sheets_still_rejected(tmp_path: Path) -> None:
    out = _batch(
        tmp_path,
        {
            "Rules": (Kind.RULE_REGISTER, KIND_DATA[Kind.RULE_REGISTER]([1])),
            "History": (Kind.HISTORICAL_SOURCE_LOG, KIND_DATA[Kind.HISTORICAL_SOURCE_LOG]([1])),
        },
    )
    target = tmp_path / "export.csv"
    before = _seed(target)
    assert _export(out, target, Kind.RULE_REGISTER, "--sheet", "Rulez") == 2
    assert _export(out, target, Kind.RULE_REGISTER, "--sheet", "History") == 2
    assert _export(out, target, Kind.SEARCH_LOG, "--sheet", "Rules") == 2
    assert _pair(target) == before


# --- M0-007 recoverable publication ------------------------------------------------------


@contextmanager
def failing_replace(fail_for: Callable[[Path], bool], times: int = 1) -> Generator[list[Path]]:
    original = Path.replace
    failed: list[Path] = []

    def replace(self: Path, target: Path) -> Path:
        if len(failed) < times and fail_for(Path(target)):
            failed.append(Path(target))
            raise PermissionError(f"simulated failure replacing {target}")
        return original(self, target)

    with patch.object(Path, "replace", replace):
        yield failed


def _listing(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_publish_success_replaces_both_and_cleans_up(tmp_path: Path) -> None:
    a, b = tmp_path / "rules.csv", tmp_path / "rules.csv.report.json"
    a.write_bytes(b"old a")
    publish_files([(a, b"new a"), (b, b"new b")])
    assert (a.read_bytes(), b.read_bytes()) == (b"new a", b"new b")
    assert _listing(tmp_path) == ["rules.csv", "rules.csv.report.json"]


@pytest.mark.parametrize("existing", ["both", "first", "second", "none"])
@pytest.mark.parametrize("failing", [0, 1])
def test_replace_failure_restores_previous_state(
    tmp_path: Path, existing: str, failing: int
) -> None:
    paths = [tmp_path / "rules.csv", tmp_path / "rules.csv.report.json"]
    previous: dict[Path, bytes] = {}
    if existing in ("both", "first"):
        previous[paths[0]] = b"old csv"
    if existing in ("both", "second"):
        previous[paths[1]] = b"old report"
    for path, data in previous.items():
        path.write_bytes(data)
    with (
        failing_replace(lambda target: target == paths[failing]) as failed,
        pytest.raises(PublicationError) as raised,
    ):
        publish_files([(paths[0], b"new csv"), (paths[1], b"new report")])
    assert failed == [paths[failing]]
    assert not isinstance(raised.value, RollbackError)
    assert "restored" in str(raised.value)
    for path in paths:
        if path in previous:
            assert path.read_bytes() == previous[path]
        else:
            assert not path.exists()
    assert _listing(tmp_path) == sorted(p.name for p in previous)


def test_rollback_failure_is_explicit_and_keeps_backups(tmp_path: Path) -> None:
    csv_path, report = tmp_path / "rules.csv", tmp_path / "rules.csv.report.json"
    csv_path.write_bytes(b"old csv")
    report.write_bytes(b"old report")
    # Fail the report replacement, then fail restoring the CSV as well.
    calls: list[Path] = []
    original = Path.replace

    def replace(self: Path, target: Path) -> Path:
        target = Path(target)
        calls.append(target)
        if target == report or (target == csv_path and calls.count(csv_path) > 1):
            raise PermissionError("locked")
        return original(self, target)

    with patch.object(Path, "replace", replace), pytest.raises(RollbackError) as raised:
        publish_files([(csv_path, b"new csv"), (report, b"new report")])
    message = str(raised.value)
    assert "could not all be restored" in message and ".bak" in message
    backups = [p for p in tmp_path.iterdir() if p.name.endswith(".bak")]
    assert [p.read_bytes() for p in backups if p.name.startswith(".rules.csv.") and
            not p.name.startswith(".rules.csv.report")] == [b"old csv"]  # fmt: skip
    assert csv_path.read_bytes() == b"new csv"  # left as is, reported, not hidden
    assert report.read_bytes() == b"old report"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_unrelated_temporary_files_are_never_touched(tmp_path: Path) -> None:
    a, b = tmp_path / "rules.csv", tmp_path / "rules.csv.report.json"
    foreign = [tmp_path / ".rules.csv.tmp", tmp_path / ".rules.csv.report.json.tmp"]
    for path in foreign:
        path.write_bytes(b"someone else's file")
    publish_files([(a, b"a"), (b, b"b")])
    with failing_replace(lambda target: target == b), pytest.raises(PublicationError):
        publish_files([(a, b"a2"), (b, b"b2")])
    assert [p.read_bytes() for p in foreign] == [b"someone else's file"] * 2
    assert _listing(tmp_path) == sorted(
        [".rules.csv.report.json.tmp", ".rules.csv.tmp", a.name, b.name]
    )


def test_publish_requires_distinct_paths(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="distinct"):
        publish_files([(tmp_path / "x", b"1"), (tmp_path / "x", b"2")])


def test_cli_export_pair_is_restored_after_report_failure(tmp_path: Path) -> None:
    out = _batch(tmp_path, {"Rules": (Kind.RULE_REGISTER, KIND_DATA[Kind.RULE_REGISTER]([1]))})
    target = tmp_path / "rules.csv"
    assert _export(out, target, Kind.RULE_REGISTER) == 0
    before = _pair(target)
    report = target.with_name("rules.csv.report.json")
    with failing_replace(lambda t: t == report):
        assert _export(out, target, Kind.RULE_REGISTER, "--bom") == 2
    assert _pair(target) == before
    with failing_replace(lambda t: t == target):
        assert _export(out, target, Kind.RULE_REGISTER, "--bom") == 2
    assert _pair(target) == before
    assert _export(out, target, Kind.RULE_REGISTER, "--bom") == 0
    data, report_bytes = _pair(target)
    assert data.startswith(b"\xef\xbb\xbf")
    from water_alloc.canonical import sha256_bytes

    assert json.loads(report_bytes)["sha256"] == sha256_bytes(data)  # pair is detectable


# --- M0-008 quarantined selections --------------------------------------------------------


def _bad_rule(i: int) -> dict[str, str]:
    return rule_row(**{"Rule ID": str(i), "Entry Date": "2026-14-09"})


@pytest.mark.parametrize("flags", [(), ("--legacy-snapshot",)])
@pytest.mark.parametrize("sheet", [None, "Rules"])
def test_fully_quarantined_selection_is_blocked(
    tmp_path: Path,
    capsysbinary: pytest.CaptureFixture[bytes],
    flags: tuple[str, ...],
    sheet: str | None,
) -> None:
    out = _batch(tmp_path, {"Rules": (Kind.RULE_REGISTER, rules_csv([_bad_rule(1), _bad_rule(2)]))})
    target = tmp_path / "export.csv"
    before = _seed(target)
    capsysbinary.readouterr()
    extra = ("--sheet", sheet) if sheet else ()
    assert _export(out, target, Kind.RULE_REGISTER, *extra, *flags) == 1
    result = json.loads(capsysbinary.readouterr().out)
    assert "quarantined" in result["error"]
    assert (result["selected_records"], result["exported_records"]) == (2, 0)
    assert result["excluded_quarantined_records"] == 2
    assert _pair(target) == before


@pytest.mark.parametrize("sheet", [None, "Rules A"])
def test_partially_quarantined_selection_exports_staged_and_discloses_exclusions(
    tmp_path: Path, sheet: str | None
) -> None:
    out = _batch(
        tmp_path,
        {
            "Rules A": (
                Kind.RULE_REGISTER,
                rules_csv([rule_row(**{"Rule ID": "1"}), _bad_rule(2)]),
            ),
            "Rules B": (
                Kind.RULE_REGISTER,
                rules_csv([rule_row(**{"Rule ID": "3"}), _bad_rule(4)]),
            ),
        },
    )
    quarantined = [
        json.loads(line)
        for line in (out / "deterministic/quarantine.jsonl").read_bytes().split(b"\n")
        if line
    ]
    target = tmp_path / "export.csv"
    extra = ("--sheet", sheet) if sheet else ()
    assert _export(out, target, Kind.RULE_REGISTER, *extra) == 0
    report = json.loads(target.with_name("export.csv.report.json").read_bytes())
    expected_ids = [r["import_record_id"] for r in quarantined if sheet in (None, r["sheet"])]
    assert report["excluded_quarantined_import_record_ids"] == expected_ids
    assert report["excluded_quarantined_records"] == len(expected_ids)
    assert report["exported_records"] == report["rows"] == (1 if sheet else 2)
    assert report["selected_records"] == report["exported_records"] + len(expected_ids)
    assert report["scope"] == {"kind": "rule_register", "sheet": sheet}
    assert target.read_bytes().count(b"\r\n") == 1 + report["exported_records"]


def test_partial_selection_keeps_strict_validation_and_reports_counts(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    rows = [rule_row(**{"Rule ID": "1", "Source Location": "Article 9"}), _bad_rule(2)]
    out = _batch(tmp_path, {"Rules": (Kind.RULE_REGISTER, rules_csv(rows))})
    target = tmp_path / "export.csv"
    before = _seed(target)
    capsysbinary.readouterr()
    assert _export(out, target, Kind.RULE_REGISTER) == 1  # pdf_page_missing is strict error
    result = json.loads(capsysbinary.readouterr().out)
    assert {e["code"] for e in result["strict_errors"]} == {"pdf_page_missing"}
    assert result["excluded_quarantined_records"] == 1
    assert result["selected_records"] == 2
    assert result["candidate_records"] == 1
    assert result["exported_records"] == result["rows"] == 0
    assert _pair(target) == before
    assert _export(out, target, Kind.RULE_REGISTER, "--legacy-snapshot") == 0
    report = json.loads(target.with_name("export.csv.report.json").read_bytes())
    assert (report["exported_records"], report["excluded_quarantined_records"]) == (1, 1)
