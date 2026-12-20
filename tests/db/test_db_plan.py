"""Offline M1a checks: verified snapshot, load plan, projection limits, conflict classes.

No database is needed; these always run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from water_alloc.canonical import canonical_json, pretty_json, sha256_bytes, sha256_text
from water_alloc.db.conflict import classify_conflict
from water_alloc.db.plan import SnapshotRejectedError, build_load_plan
from water_alloc.db.projection import Projection, representable
from water_alloc.legacy_import.integrity import (
    DETERMINISTIC,
    StagingSnapshot,
    verify_staging,
    verify_staging_full,
)

from db.dbfixtures import derived_synthetic_rules, edit_json, edit_jsonl, reseal, snapshot, stage

# Golden vectors produced by the v0.1.0 tag's code (git archive v0.1.0) for the
# derived SyntheticRules fixture: M1a must not change M0 identifiers or bytes.
GOLDEN_SOURCE_SHA256 = "e6975e5c115710f4f3567a1dd459af5501d0c9d36fa3e1d58339afec88914dc1"
GOLDEN = {
    None: (
        "a175b46e-7126-5f21-b7fa-68813f544259",
        "6dd5c768ec6fdad00f6aadee78364c19f7eeab499890431b9cc466c1557f4574",
    ),
    "%m/%d/%Y": (
        "c1b86566-5ab3-588a-b9db-dcacd98d4069",
        "4a2c3bc0c5612cbe131105d8ccc827143585fb0f0f9e7e7d2ea096cb114e17ec",
    ),
}


@pytest.fixture
def fixture_out(tmp_path: Path) -> Path:
    return stage(tmp_path, derived_synthetic_rules(), out="a")


def _rejected(out: Path) -> SnapshotRejectedError:
    with pytest.raises(SnapshotRejectedError) as info:
        build_load_plan(snapshot(out))
    return info.value


# --- verified snapshot and golden outputs ----------------------------------------------------
@pytest.mark.parametrize("date_format", [None, "%m/%d/%Y"])
def test_m0_golden_identifiers_and_bytes_are_unchanged(
    tmp_path: Path, date_format: str | None
) -> None:
    data = derived_synthetic_rules()
    assert sha256_bytes(data) == GOLDEN_SOURCE_SHA256
    snap = snapshot(stage(tmp_path, data, out="g", date_format=date_format))
    assert (snap.batch_id, snap.fingerprint) == GOLDEN[date_format]


def test_full_snapshot_agrees_with_verify_staging(fixture_out: Path) -> None:
    full = verify_staging_full(fixture_out)
    legacy = verify_staging(fixture_out)
    assert isinstance(legacy, StagingSnapshot)
    assert isinstance(legacy.staged, list)
    assert legacy.batch_id == full.batch_id
    assert legacy.staged == list(full.staged)
    assert legacy.quarantined == list(full.quarantined)
    assert legacy.manifest == full.manifest
    assert legacy.sheets == full.sheets
    det = fixture_out / DETERMINISTIC
    for name, data in full.artifacts.items():
        assert (det / name).read_bytes() == data
    assert full.fingerprint == sha256_bytes((det / "artifacts.sha256").read_bytes())


def test_snapshot_bytes_are_read_only_and_survive_source_mutation(fixture_out: Path) -> None:
    snap = verify_staging_full(fixture_out)
    before = dict(snap.artifacts)
    det = fixture_out / DETERMINISTIC
    for path in det.iterdir():
        path.write_bytes(b"mutated after verification\n")
    with pytest.raises(TypeError):
        snap.artifacts["staged.jsonl"] = b""  # type: ignore[index]
    assert dict(snap.artifacts) == before
    plan = build_load_plan(snap)
    assert {r["name"]: r["content"] for r in plan.artifact_rows} == before


def test_artifact_reads_are_bounded(fixture_out: Path) -> None:
    from water_alloc.legacy_import.integrity import StagingIntegrityError

    with pytest.raises(StagingIntegrityError, match="byte artifact limit"):
        verify_staging_full(fixture_out, max_artifact_bytes=64)


# --- the plan -------------------------------------------------------------------------------
def test_plan_for_acceptance_fixture(fixture_out: Path) -> None:
    plan = build_load_plan(snapshot(fixture_out))
    counts = plan.counts()
    assert (counts["records"], counts["staged"], counts["quarantined"]) == (2, 1, 1)
    assert counts["artifacts"] == 6 and counts["crosswalk"] == 2
    assert plan.incomplete() == {
        "records": 0,
        "issues": 0,
        "files": 0,
        "crosswalk": 0,
        "manifest": 0,
    }
    ambiguous = next(r for r in plan.record_rows if r["disposition"] == "quarantined")
    assert ambiguous["ordinal"] == 1 and ambiguous["record_shape"] == "parsed"
    assert "Entry Date" not in ambiguous["normalized"]
    assert plan.file_rows[0]["date_format"] is None
    assert {r["artifact_name"] for r in plan.record_rows} == {"staged.jsonl", "quarantine.jsonl"}


def test_supplied_date_format_is_preserved_distinctly(tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="b", date_format="%m/%d/%Y")
    plan = build_load_plan(snapshot(out))
    assert plan.file_rows[0]["date_format"] == "%m/%d/%Y"
    assert plan.counts()["staged"] == 2


# --- tampering with recomputed outer checksums ------------------------------------------------
def _forge_everywhere(out: Path, batch: str) -> None:
    edit_json(out, "manifest.json", lambda m: m.update(import_batch_id=batch), seal=False)
    edit_json(out, "profile.json", lambda p: p.update(import_batch_id=batch), seal=False)

    def rebatch(records: list[dict[str, Any]]) -> None:
        for record in records:
            record["import_batch_id"] = batch

    for name in ("staged.jsonl", "quarantine.jsonl"):
        edit_jsonl(out, name, rebatch, seal=False)
    reseal(out)


def test_forged_batch_id_is_rejected(fixture_out: Path) -> None:
    _forge_everywhere(fixture_out, "00000000-0000-5000-8000-000000000001")
    error = _rejected(fixture_out)
    assert (error.outcome, error.code) == ("rejected_inconsistent", "batch_id_mismatch")


def test_forged_record_id_is_rejected(fixture_out: Path) -> None:
    edit_jsonl(
        fixture_out,
        "staged.jsonl",
        lambda rs: rs[0].update(import_record_id="00000000-0000-5000-8000-000000000002"),
    )
    edit_json(
        fixture_out,
        "profile.json",
        lambda p: None,
    )
    assert _rejected(fixture_out).code == "record_id_mismatch"


def test_tampered_content_digest_is_rejected(fixture_out: Path) -> None:
    edit_jsonl(fixture_out, "staged.jsonl", lambda rs: rs[0].update(content_sha256="0" * 64))
    assert _rejected(fixture_out).code == "content_hash_mismatch"


def test_edited_field_without_new_digest_is_rejected(fixture_out: Path) -> None:
    edit_jsonl(fixture_out, "staged.jsonl", lambda rs: rs[0]["fields"].update(Country="Spein"))
    assert _rejected(fixture_out).code == "content_hash_mismatch"


def test_edited_field_with_recomputed_digest_is_caught_by_the_crosswalk_or_profile(
    tmp_path: Path,
) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="c")

    def change(records: list[dict[str, Any]]) -> None:
        record = records[0]
        record["fields"]["Rule ID"] = "999"
        record["content_sha256"] = sha256_text(
            canonical_json({"fields": record["fields"], "extra": record["extra"]})
        )

    edit_jsonl(out, "staged.jsonl", change)
    assert _rejected(out).code == "crosswalk_mismatch"


def test_disposition_must_follow_from_issues(fixture_out: Path) -> None:
    def demote(records: list[dict[str, Any]]) -> None:
        for issue in records[0]["issues"]:
            issue["severity"] = "warning"

    edit_jsonl(fixture_out, "quarantine.jsonl", demote)
    assert _rejected(fixture_out).code == "disposition_mismatch"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda p: p["files"][0]["counts"].update(staged=5), "count_mismatch"),
        (lambda p: p["by_sheet"]["R1"].update(records=7), "count_mismatch"),
        (lambda p: p["files"][0]["counts"].update(empty_padding=1), "padding_mismatch"),
        (
            lambda p: p["files"][0].update(empty_padding_ordinal_ranges=[[9, 9]]),
            "padding_mismatch",
        ),
        (lambda p: p.update(issues={}), "issue_profile_mismatch"),
        (
            lambda p: p["possible_evidence_encoding_loss"].update(records=3),
            "encoding_loss_mismatch",
        ),
        (lambda p: p["files"][0].update(file_name="other.csv"), "profile_mismatch"),
    ],
)
def test_tampered_profile_is_rejected(fixture_out: Path, change: Any, code: str) -> None:
    edit_json(fixture_out, "profile.json", change)
    assert _rejected(fixture_out).code == code


def test_ordinal_coverage_is_checked(fixture_out: Path) -> None:
    def shrink(p: dict[str, Any]) -> None:
        p["files"][0]["counts"]["physical_records_including_header"] = 5

    edit_json(fixture_out, "profile.json", shrink)
    assert _rejected(fixture_out).code == "ordinal_coverage_mismatch"


def _edit_crosswalk(out: Path, change: Any) -> None:
    path = out / DETERMINISTIC / "crosswalk_proposed.csv"
    lines = path.read_bytes().split(b"\r\n")
    path.write_bytes(b"\r\n".join(change(lines)))
    reseal(out)


@pytest.mark.parametrize(
    "change",
    [
        lambda lines: [lines[0], lines[1], b""],  # missing row
        lambda lines: [lines[0], lines[1], lines[2], lines[2], b""],  # repeated row
        lambda lines: [lines[0], lines[1], lines[2].replace(b"unique", b"missing"), b""],
        lambda lines: [lines[0], lines[1], lines[2], lines[1].replace(b",1,", b",9,"), b""],
    ],
    ids=["missing", "repeated", "changed", "extra"],
)
def test_tampered_crosswalk_is_rejected(fixture_out: Path, change: Any) -> None:
    assert _rejected_after(fixture_out, lambda: _edit_crosswalk(fixture_out, change)) == (
        "crosswalk_mismatch"
    )


def _rejected_after(out: Path, action: Any) -> str:
    action()
    return _rejected(out).code


def test_unsupported_contract_is_rejected_before_any_row(fixture_out: Path) -> None:
    edit_json(fixture_out, "manifest.json", lambda m: m.update(contract_sha256="f" * 64))
    error = _rejected(fixture_out)
    assert (error.outcome, error.code) == ("rejected_unsupported", "contract_unsupported")


def test_minted_identity_is_rejected(fixture_out: Path) -> None:
    edit_jsonl(
        fixture_out, "staged.jsonl", lambda rs: rs[0].update(persistent_rule_uuid="not-allowed")
    )
    assert _rejected(fixture_out).code == "identity_flag_set"


def test_record_order_is_m0_order(tmp_path: Path) -> None:
    from synthetic import rule_row, rules_csv

    out = stage(tmp_path, rules_csv([rule_row(**{"Rule ID": str(i)}) for i in (1, 2, 3)]), out="o")
    edit_jsonl(out, "staged.jsonl", lambda rs: rs.reverse())
    assert _rejected(out).code == "record_order_invalid"


# --- projection limits ----------------------------------------------------------------------
def test_real_nul_is_unrepresentable_but_literal_backslash_u0000_is_text() -> None:
    assert not representable("evidence\x00hidden")
    assert representable("evidence \\u0000 literal")
    assert not representable({"key\x00": "v"})
    assert not representable(["ok", ["deep\x00"]])
    assert not representable("lone \ud800 surrogate")
    assert representable({"ok": None, "n": 1, "list": ["\u2028", "\u0085", "שלום", "😀"]})


def test_projection_records_failed_columns_without_altering_values() -> None:
    projection = Projection()
    assert projection.column("fields", {"a": "x\x00y"}) is None
    assert projection.column("extra", {"b": "\\u0000"}) == {"b": "\\u0000"}
    assert projection.flags() == {
        "projection_complete": False,
        "unrepresentable_columns": ["fields"],
    }


def test_nul_in_staged_evidence_gives_incomplete_projection(tmp_path: Path) -> None:
    from synthetic import rule_row, rules_csv

    rows = [rule_row(**{"Exact Original-Language Evidence": "Artículo 8\x00 texto"})]
    plan = build_load_plan(snapshot(stage(tmp_path, rules_csv(rows), out="n")))
    record = plan.record_rows[0]
    assert record["disposition"] == "staged" and record["record_shape"] == "parsed"
    assert record["projection_complete"] is False
    assert record["fields"] is None and record["raw_cells"] is None
    assert record["content_sha256"] is not None and record["normalized"] is not None
    assert plan.incomplete()["records"] == 1


def test_nul_in_sheet_name_rejects_the_batch(tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="s", sheet="R\x001")
    error = _rejected(out)
    assert (error.outcome, error.code) == ("rejected_unrepresentable", "key_unrepresentable")


# --- conflict classification ----------------------------------------------------------------
def _variant(tmp_path: Path, **kwargs: Any) -> dict[str, bytes]:
    return dict(snapshot(stage(tmp_path, derived_synthetic_rules(), **kwargs)).artifacts)


def test_rename_is_provenance_only(tmp_path: Path) -> None:
    stored = _variant(tmp_path, out="x")
    incoming = _variant(tmp_path, out="y", file_name="renamed.csv")
    klass, paths = classify_conflict(stored, incoming)
    assert klass == "provenance_only"
    assert "manifest.json:inputs/0/file_name" in paths


def test_tool_version_only_is_provenance_only(tmp_path: Path) -> None:
    stored = _variant(tmp_path, out="x")
    out = stage(tmp_path, derived_synthetic_rules(), out="y")
    edit_json(out, "manifest.json", lambda m: m.update(tool_version="0.1.1"))
    klass, paths = classify_conflict(stored, dict(snapshot(out).artifacts))
    assert (klass, paths) == ("provenance_only", ["manifest.json:tool_version"])


def test_equal_records_with_other_metadata_change_are_unclassified(tmp_path: Path) -> None:
    stored = _variant(tmp_path, out="x")
    out = stage(tmp_path, derived_synthetic_rules(), out="y")
    edit_json(
        out,
        "manifest.json",
        lambda m: m["rejected_inputs"].append({"sheet": "R2", "reason": "duplicate of R1"}),
    )
    klass, paths = classify_conflict(stored, dict(snapshot(out).artifacts))
    assert klass == "unclassified"
    assert "manifest.json:rejected_inputs (length)" in paths


def test_sheet_keys_are_redacted_in_paths(tmp_path: Path) -> None:
    stored = _variant(tmp_path, out="x")
    out = stage(tmp_path, derived_synthetic_rules(), out="y")
    edit_json(out, "profile.json", lambda p: p["by_sheet"]["R1"].update(countries=9))
    klass, paths = classify_conflict(stored, dict(snapshot(out).artifacts))
    assert klass == "unclassified"
    assert "profile.json:by_sheet/*/countries" in paths
    assert not any("R1" in path for path in paths)


def test_non_canonical_bytes_are_unclassified(tmp_path: Path) -> None:
    stored = _variant(tmp_path, out="x")
    incoming = dict(stored)
    manifest = json.loads(stored["manifest.json"])
    incoming["manifest.json"] = json.dumps(manifest, sort_keys=True).encode()
    assert pretty_json(manifest).encode() != incoming["manifest.json"]
    assert classify_conflict(stored, incoming)[0] == "unclassified"


def test_record_difference_is_content(tmp_path: Path) -> None:
    stored = _variant(tmp_path, out="x")
    incoming = dict(stored)
    incoming["staged.jsonl"] = stored["staged.jsonl"] + b"{}\n"
    assert classify_conflict(stored, incoming) == ("content", ["staged.jsonl"])
