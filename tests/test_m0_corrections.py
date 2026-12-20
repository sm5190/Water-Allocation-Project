"""Regression tests for review findings M0-001 to M0-005."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from water_alloc.canonical import pretty_json, sha256_bytes
from water_alloc.cli import main
from water_alloc.contracts.model import Kind
from water_alloc.contracts.validation import encoding_loss_signals, validate_record
from water_alloc.export.csv_writer import (
    HistoricalRecordRejectedError,
    UnknownSheetError,
    export_records,
    select_records,
)
from water_alloc.legacy_import.integrity import (
    ARTIFACT_NAMES,
    CHECKSUM_FILE,
    DETERMINISTIC,
    StagingIntegrityError,
    parse_jsonl,
    verify_staging,
)
from water_alloc.legacy_import.pipeline import InputError, build_artifacts, load_records, run_import
from water_alloc.legacy_import.reconcile import reconcile
from water_alloc.legacy_import.stager import InputSpec

from synthetic import HL, csv_bytes, dict_rows, historical_row, rule_row, rules_csv


def _import(tmp_path: Path, rows: list[dict[str, str]], name: str = "out") -> Path:
    src = tmp_path / f"{name}.csv"
    src.write_bytes(rules_csv(rows))
    hist = tmp_path / f"{name}_hist.csv"
    hist.write_bytes(csv_bytes(HL, dict_rows(HL, [historical_row()])))
    out = tmp_path / name
    run_import(
        [
            InputSpec(Kind.RULE_REGISTER, "Register 1", src),
            InputSpec(Kind.HISTORICAL_SOURCE_LOG, "Historical Log", hist),
        ],
        out,
    )
    return out


def _reseal(out: Path) -> None:
    """Recompute manifest digests and the checksum file after a deliberate edit,
    so the test reaches the structural checks behind the checksum check."""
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


def _cli(*argv: str) -> int:
    return main(list(argv))


# --- M0-001 unknown sheet export ---------------------------------------------------------


def test_mistyped_sheet_fails_with_exit_2_and_keeps_existing_export(
    tmp_path: Path, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    out = _import(tmp_path, [rule_row()])
    target = tmp_path / "exp" / "rules.csv"
    assert _cli("export", "--staging", str(out), "--kind", "rule_register",
                "--sheet", "Register 1", "--out", str(target)) == 0  # fmt: skip
    before = target.read_bytes(), (tmp_path / "exp" / "rules.csv.report.json").read_bytes()
    capsysbinary.readouterr()
    code = _cli("export", "--staging", str(out), "--kind", "rule_register",
                "--sheet", "Register l", "--out", str(target))  # fmt: skip
    assert code == 2
    assert b"not in this import batch" in capsysbinary.readouterr().err
    after = target.read_bytes(), (tmp_path / "exp" / "rules.csv.report.json").read_bytes()
    assert after == before
    assert sorted(p.name for p in target.parent.iterdir()) == ["rules.csv", "rules.csv.report.json"]


def test_genuinely_empty_imported_sheet_exports_header_only(tmp_path: Path) -> None:
    # The sheet was imported but holds no records at all (header only). Exporting
    # it is legitimate. (A sheet whose records are all quarantined is not empty:
    # see M0-008 and test_m0_export_safety.py.)
    out = _import(tmp_path, [])
    target = tmp_path / "empty.csv"
    code = _cli("export", "--staging", str(out), "--kind", "rule_register",
                "--sheet", "Register 1", "--out", str(target))  # fmt: skip
    assert code == 0
    assert target.read_bytes().count(b"\r\n") == 1
    report = json.loads((tmp_path / "empty.csv.report.json").read_bytes())
    assert report["rows"] == 0 and report["sheet"] == "Register 1"
    assert report["selected_records"] == 0 and report["excluded_quarantined_records"] == 0


def test_known_sheet_of_another_kind_is_rejected_even_when_empty(tmp_path: Path) -> None:
    known = {"Register 1": "rule_register", "Historical Log": "historical_source_log"}
    with pytest.raises(HistoricalRecordRejectedError):
        select_records([], Kind.RULE_REGISTER, "Historical Log", known_sheets=known)
    with pytest.raises(UnknownSheetError):
        select_records([], Kind.RULE_REGISTER, "Register 2", known_sheets=known)
    assert select_records([], Kind.RULE_REGISTER, "Register 1", known_sheets=known) == []


# --- M0-002 staging integrity -------------------------------------------------------------


@pytest.mark.parametrize("name", [*ARTIFACT_NAMES, CHECKSUM_FILE])
def test_missing_artifact_is_detected(tmp_path: Path, name: str) -> None:
    out = _import(tmp_path, [rule_row()])
    (out / DETERMINISTIC / name).unlink()
    with pytest.raises(StagingIntegrityError, match="missing artifacts"):
        verify_staging(out)


def test_not_an_import_directory(tmp_path: Path) -> None:
    with pytest.raises(StagingIntegrityError, match="not an import output"):
        load_records(tmp_path)


@pytest.mark.parametrize(
    "name", ["staged.jsonl", "quarantine.jsonl", "profile.json", "crosswalk_proposed.csv"]
)
def test_modified_artifact_fails_checksum(tmp_path: Path, name: str) -> None:
    out = _import(tmp_path, [rule_row(), rule_row(**{"Rule ID": "2", "Entry Date": "1/2/2026"})])
    path = out / DETERMINISTIC / name
    original = path.read_bytes()
    assert b"Spain" in original
    path.write_bytes(original.replace(b"Spain", b"Spaim", 1))
    with pytest.raises(StagingIntegrityError, match="checksum"):
        verify_staging(out)


def test_modified_manifest_fails_checksum(tmp_path: Path) -> None:
    out = _import(tmp_path, [rule_row()])
    path = out / DETERMINISTIC / "manifest.json"
    original = path.read_bytes()
    assert b'"staged": 2' in original
    path.write_bytes(original.replace(b'"staged": 2', b'"staged": 3'))
    with pytest.raises(StagingIntegrityError, match=r"manifest\.json does not match"):
        verify_staging(out)


def test_truncated_jsonl_is_detected_even_with_matching_checksums(tmp_path: Path) -> None:
    out = _import(tmp_path, [rule_row(), rule_row(**{"Rule ID": "2"})])
    path = out / DETERMINISTIC / "staged.jsonl"
    path.write_bytes(path.read_bytes()[:-40])
    with pytest.raises(StagingIntegrityError, match="checksum"):
        verify_staging(out)
    _reseal(out)
    with pytest.raises(StagingIntegrityError, match="truncated"):
        verify_staging(out)


def test_malformed_jsonl_line_is_a_controlled_error(tmp_path: Path) -> None:
    out = _import(tmp_path, [rule_row()])
    path = out / DETERMINISTIC / "staged.jsonl"
    path.write_bytes(path.read_bytes() + b"{not json}\n")
    _reseal(out)
    with pytest.raises(
        StagingIntegrityError, match=r"staged\.jsonl line 3 is not valid UTF-8 JSON"
    ):
        verify_staging(out)


def _edit_staged(out: Path, change: dict[str, object]) -> None:
    path = out / DETERMINISTIC / "staged.jsonl"
    records = parse_jsonl("staged.jsonl", path.read_bytes())
    records[0].update(change)
    path.write_bytes(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in records).encode()
    )
    _reseal(out)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"import_batch_id": "00000000-0000-5000-8000-000000000000"}, "belongs to batch"),
        ({"sheet": "Register 9"}, "not in the manifest"),
        ({"kind": "search_log"}, "has kind"),
        ({"disposition": "quarantined"}, "has disposition"),
    ],
)
def test_inconsistent_records_are_detected(
    tmp_path: Path, change: dict[str, object], message: str
) -> None:
    out = _import(tmp_path, [rule_row()])
    _edit_staged(out, change)
    with pytest.raises(StagingIntegrityError, match=message):
        verify_staging(out)


def test_inconsistent_counts_and_duplicate_ids_are_detected(tmp_path: Path) -> None:
    out = _import(tmp_path, [rule_row(), rule_row(**{"Rule ID": "2"})])
    path = out / DETERMINISTIC / "staged.jsonl"
    first = path.read_bytes().split(b"\n")[0] + b"\n"
    path.write_bytes(first)
    _reseal(out)
    with pytest.raises(StagingIntegrityError, match="manifest says 3"):
        verify_staging(out)
    path.write_bytes(path.read_bytes() * 3)
    _reseal(out)
    with pytest.raises(StagingIntegrityError, match="repeats import_record_id"):
        verify_staging(out)


def test_wrong_manifest_schema_and_profile_batch(tmp_path: Path) -> None:
    out = _import(tmp_path, [rule_row()])
    det = out / DETERMINISTIC
    manifest = json.loads((det / "manifest.json").read_bytes())
    manifest["schema"] = "water_alloc.import_manifest/0"
    (det / "manifest.json").write_bytes(pretty_json(manifest).encode())
    _reseal(out)
    with pytest.raises(StagingIntegrityError, match="manifest schema"):
        verify_staging(out)

    out = _import(tmp_path, [rule_row()], name="second")
    det = out / DETERMINISTIC
    profile = json.loads((det / "profile.json").read_bytes())
    profile["import_batch_id"] = "other"
    (det / "profile.json").write_bytes(pretty_json(profile).encode())
    _reseal(out)
    with pytest.raises(StagingIntegrityError, match="profile belongs to a different batch"):
        verify_staging(out)


def test_export_and_reconcile_refuse_corrupt_staging_without_writing(tmp_path: Path) -> None:
    good = _import(tmp_path, [rule_row()], name="good")
    bad = _import(tmp_path, [rule_row()], name="bad")
    (bad / DETERMINISTIC / "profile.json").write_bytes(b"{}")
    target = tmp_path / "exp.csv"
    target.write_bytes(b"previous valid export\r\n")
    code = _cli("export", "--staging", str(bad), "--kind", "rule_register", "--out", str(target))
    assert code == 2
    assert target.read_bytes() == b"previous valid export\r\n"
    assert not (tmp_path / "exp.csv.report.json").exists()
    rec = tmp_path / "rec.json"
    assert _cli("reconcile", "--old", str(good), "--new", str(bad), "--out", str(rec)) == 2
    assert not rec.exists()


def test_corrupt_existing_manifest_is_never_overwritten(tmp_path: Path) -> None:
    out = _import(tmp_path, [rule_row()])
    (out / DETERMINISTIC / "manifest.json").write_bytes(b"\x00garbage")
    src = tmp_path / "other.csv"
    src.write_bytes(rules_csv([rule_row(**{"Rule ID": "7"})]))
    code = _cli("import", "--input", "rule_register", "R", str(src), "--out", str(out))
    assert code == 2
    assert (out / DETERMINISTIC / "manifest.json").read_bytes() == b"\x00garbage"


# --- M0-003 Unicode line separators -------------------------------------------------------

SEPARATORS = "\u2028\u2029\u0085\x0b\x0c\x1c\x1d\x1e"


def test_unicode_line_separators_survive_import_load_reconcile_and_export(
    tmp_path: Path,
) -> None:
    evidence = f"Artículo 1{SEPARATORS}المادة ٢\u2028第三条\u2029fin"
    rows = [rule_row(**{"Exact Original-Language Evidence": evidence, "Area Name": "A\u2028B"})]
    out = _import(tmp_path, rows)
    staged = load_records(out)
    rules = [r for r in staged if r["kind"] == "rule_register"]
    assert len(rules) == 1
    assert rules[0]["fields"]["Exact Original-Language Evidence"] == evidence
    assert rules[0]["fields"]["Area Name"] == "A\u2028B"
    data, _ = export_records(Kind.RULE_REGISTER, rules)
    assert data == rules_csv(rows)
    again = _import(tmp_path, rows, name="again")
    result = reconcile(load_records(out, True), load_records(again, True), "a", "b")
    assert result["summary"] == {"unchanged": 2}


def test_parse_jsonl_splits_on_lf_only() -> None:
    line = json.dumps({"text": f"a{SEPARATORS}b"}, ensure_ascii=False).encode("utf-8")
    records = parse_jsonl("x.jsonl", line + b"\n" + line + b"\n")
    assert [r["text"] for r in records] == [f"a{SEPARATORS}b"] * 2
    with pytest.raises(ValueError, match="line 1 is empty"):
        parse_jsonl("x.jsonl", b"\n")
    with pytest.raises(ValueError, match="not a JSON object"):
        parse_jsonl("x.jsonl", b"[1]\n")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        parse_jsonl("x.jsonl", b'{"a":"\xff"}\n')


# --- M0-004 duplicate inputs -----------------------------------------------------------------


def test_duplicate_inputs_give_the_same_batch_in_any_order(tmp_path: Path) -> None:
    data = rules_csv([rule_row()])
    (tmp_path / "z_first.csv").write_bytes(data)
    (tmp_path / "a_second.csv").write_bytes(data)
    one = InputSpec(Kind.RULE_REGISTER, "Sheet B", tmp_path / "z_first.csv")
    two = InputSpec(Kind.RULE_REGISTER, "Sheet A", tmp_path / "a_second.csv")
    forward = build_artifacts([one, two])
    backward = build_artifacts([two, one])
    assert forward[0] == backward[0]
    assert forward[1] == backward[1]  # every artifact byte-identical
    assert forward[3] == [
        {"sheet": "Sheet B", "sha256": sha256_bytes(data), "reason": "duplicate of Sheet A"}
    ]
    manifest = json.loads(forward[1]["manifest.json"])
    assert [i["sheet"] for i in manifest["inputs"]] == ["Sheet A"]
    provenance = manifest["rejected_inputs"][0]
    assert provenance["file_name"] == "z_first.csv"
    assert provenance["kind"] == "rule_register"


@pytest.mark.parametrize(
    "second",
    [
        {"kind": Kind.SEARCH_LOG},
        {"encoding": "utf-8-sig"},
        {"date_format": "%m/%d/%Y"},
    ],
)
def test_conflicting_duplicate_declarations_are_refused(
    tmp_path: Path, second: dict[str, object]
) -> None:
    data = rules_csv([rule_row()])
    (tmp_path / "a.csv").write_bytes(data)
    (tmp_path / "b.csv").write_bytes(data)
    first = InputSpec(Kind.RULE_REGISTER, "A", tmp_path / "a.csv")
    options: dict[str, object] = {
        "kind": Kind.RULE_REGISTER,
        "encoding": "auto",
        "date_format": None,
    }
    options.update(second)
    other = InputSpec(
        options["kind"],  # type: ignore[arg-type]
        "B",
        tmp_path / "b.csv",
        options["encoding"],  # type: ignore[arg-type]
        options["date_format"],  # type: ignore[arg-type]
    )
    for order in ([first, other], [other, first]):
        with pytest.raises(InputError, match="declared differently"):
            build_artifacts(order)


# --- M0-005 possible evidence encoding loss ----------------------------------------------


@pytest.mark.parametrize(
    "evidence",
    [
        "???? ?????? ??????",
        "Art. 5: ??? del agua",
        "La extracci??n no podr? superar",
        "?? inicio del texto",
        "Texto con car\ufffdcter perdido",
        "\ufffd",
    ],
)
def test_possible_encoding_loss_is_flagged_and_preserved(evidence: str) -> None:
    assert encoding_loss_signals(evidence)
    row = rule_row(**{"Exact Original-Language Evidence": evidence})
    for mode in ("legacy", "strict"):
        issues, normalized = validate_record(Kind.RULE_REGISTER, dict(row), mode)
        flagged = [i for i in issues if i.code == "possible_evidence_encoding_loss"]
        assert [(i.severity, i.field) for i in flagged] == [
            ("warning", "Exact Original-Language Evidence")
        ]
        assert "Exact Original-Language Evidence" not in normalized
    assert row["Exact Original-Language Evidence"] == evidence


@pytest.mark.parametrize(
    "evidence",
    [
        "¿Está permitido el riego?",
        "Is it allowed?? Yes, under Article 4.",
        "¿Qué??",
        "(véase el artículo 3)??",
        "المادة ٥: يحظر الاستخراج",
        "第五条 取水许可",
        "What?",
    ],
)
def test_ordinary_question_marks_are_not_flagged(evidence: str) -> None:
    assert encoding_loss_signals(evidence) == {}
    row = rule_row(**{"Exact Original-Language Evidence": evidence})
    issues, _ = validate_record(Kind.RULE_REGISTER, dict(row), "legacy")
    assert "possible_evidence_encoding_loss" not in {i.code for i in issues}


def test_only_evidence_fields_are_checked() -> None:
    row = rule_row(**{"Area Name": "????"})
    issues, _ = validate_record(Kind.RULE_REGISTER, dict(row), "legacy")
    assert "possible_evidence_encoding_loss" not in {i.code for i in issues}


def test_encoding_loss_is_reported_separately_in_profile(tmp_path: Path) -> None:
    rows = [
        rule_row(**{"Rule ID": "1"}),
        rule_row(**{"Rule ID": "2", "Exact Original-Language Evidence": "???? ????"}),
        rule_row(**{"Rule ID": "3", "Exact Original-Language Evidence": "x\ufffdy"}),
    ]
    out = _import(tmp_path, rows)
    records = {r["fields"]["Rule ID"]: r for r in load_records(out) if r["kind"] == "rule_register"}
    assert all(r["disposition"] == "staged" for r in records.values())
    assert records["2"]["fields"]["Exact Original-Language Evidence"] == "???? ????"
    profile = json.loads((out / DETERMINISTIC / "profile.json").read_bytes())
    section = profile["possible_evidence_encoding_loss"]
    assert section["records"] == 2
    assert section["by_sheet"] == {"Register 1": 2}
    assert [i["import_record_id"] for i in section["review_required"]] == [
        records["2"]["import_record_id"],
        records["3"]["import_record_id"],
    ]
    assert section["review_required"][0]["fields"] == ["Exact Original-Language Evidence"]
