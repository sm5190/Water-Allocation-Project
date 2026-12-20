"""M1A-005: deterministic readings are recomputed with M0's own code (offline).

Every tamper below recomputes the outer checksums (``reseal``), so it reaches the
content checks. Legitimate readings, including different declared date
policies for the same bytes, must still be accepted unchanged.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from water_alloc.contracts.model import Kind
from water_alloc.db.plan import SnapshotRejectedError, build_load_plan
from water_alloc.legacy_import.pipeline import run_import
from water_alloc.legacy_import.stager import InputSpec

from db.dbfixtures import derived_synthetic_rules, edit_json, edit_jsonl, snapshot, stage
from synthetic import SL, csv_bytes, dict_rows, rule_row, rules_csv, search_row, write_demo_inputs

Records = list[dict[str, Any]]


def _rejected(out: Path) -> SnapshotRejectedError:
    with pytest.raises(SnapshotRejectedError) as info:
        build_load_plan(snapshot(out))
    return info.value


def _by_ordinal(records: Records, ordinal: int) -> dict[str, Any]:
    return next(r for r in records if r["ordinal"] == ordinal)


# --- declared date formats ---------------------------------------------------------------------
def test_reviewer_reproduction_forged_normalized_date_is_rejected(tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="m", date_format="%m/%d/%Y")
    plan = build_load_plan(snapshot(out))
    first = next(r for r in plan.record_rows if r["ordinal"] == 1)
    assert first["normalized"]["Entry Date"] == "2026-03-04"

    edit_jsonl(
        out,
        "staged.jsonl",
        lambda rs: _by_ordinal(rs, 1)["normalized"].update({"Entry Date": "2099-12-31"}),
    )
    error = _rejected(out)
    assert (error.outcome, error.code) == ("rejected_inconsistent", "normalized_mismatch")


def test_different_declared_policies_are_both_accepted_unchanged(tmp_path: Path) -> None:
    data = derived_synthetic_rules()
    dmy = build_load_plan(snapshot(stage(tmp_path, data, out="d", date_format="%d/%m/%Y")))
    mdy = build_load_plan(snapshot(stage(tmp_path, data, out="m", date_format="%m/%d/%Y")))

    def entry(plan: Any) -> str:
        return next(r for r in plan.record_rows if r["ordinal"] == 1)["normalized"]["Entry Date"]

    assert (entry(dmy), entry(mdy)) == ("2026-04-03", "2026-03-04")
    assert dmy.batch_id != mdy.batch_id


def test_reading_under_the_other_declared_policy_is_rejected(tmp_path: Path) -> None:
    """A snapshot that declares %m/%d/%Y but carries the %d/%m/%Y reading."""
    out = stage(tmp_path, derived_synthetic_rules(), out="m", date_format="%m/%d/%Y")
    edit_jsonl(
        out,
        "staged.jsonl",
        lambda rs: _by_ordinal(rs, 1)["normalized"].update({"Entry Date": "2026-04-03"}),
    )
    assert _rejected(out).code == "normalized_mismatch"


# --- ambiguous and ISO dates ---------------------------------------------------------------------
def test_ambiguous_date_cannot_gain_a_normalized_value(tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="a")
    edit_jsonl(
        out, "quarantine.jsonl", lambda rs: rs[0]["normalized"].update({"Entry Date": "2026-03-04"})
    )
    assert _rejected(out).code == "normalized_mismatch"


def test_ambiguous_date_issue_cannot_be_reworded(tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="a")

    def reword(records: Records) -> None:
        issue = next(i for i in records[0]["issues"] if i["code"] == "date_ambiguous")
        issue["detail"] += " (reworded)"

    edit_jsonl(out, "quarantine.jsonl", reword)
    assert _rejected(out).code == "issue_mismatch"


@pytest.mark.parametrize(
    "change",
    [
        lambda n: n.update({"Entry Date": "2026-12-18"}),  # incorrect value
        lambda n: n.pop("Entry Date"),  # missing normalized field
        lambda n: n.update({"Bogus Field": "x"}),  # additional normalized field
    ],
    ids=["incorrect-iso-value", "missing-field", "additional-field"],
)
def test_iso_date_normalization_must_recompute(tmp_path: Path, change: Any) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="i")
    edit_jsonl(out, "staged.jsonl", lambda rs: change(_by_ordinal(rs, 2)["normalized"]))
    assert _rejected(out).code == "normalized_mismatch"


# --- quarantined, malformed and kind-mismatched records -----------------------------------------
def _malformed(tmp_path: Path) -> Path:
    data = rules_csv([rule_row()]) + b'4,"malformed"x,QA\r\n'
    return stage(tmp_path, data, out="f")


def test_fragment_issue_must_be_m0s_parse_error(tmp_path: Path) -> None:
    out = _malformed(tmp_path)

    def retarget(records: Records) -> None:
        fragment = next(r for r in records if r["fields"] is None)
        fragment["issues"][0]["field"] = "Rule ID"

    edit_jsonl(out, "quarantine.jsonl", retarget)
    assert _rejected(out).code == "issue_mismatch"


def test_fragment_reason_text_is_a_claim_the_plan_cannot_verify(tmp_path: Path) -> None:
    """Boundary: the parse-error reason comes from the source bytes, which staging does not
    hold. A reworded reason is accepted (documented in docs/m1a-storage.md §4)."""
    out = _malformed(tmp_path)

    def reword(records: Records) -> None:
        next(r for r in records if r["fields"] is None)["issues"][0]["detail"] = "reworded"

    edit_jsonl(out, "quarantine.jsonl", reword)
    build_load_plan(snapshot(out))


def _kind_mismatch(tmp_path: Path) -> Path:
    data = csv_bytes(SL, dict_rows(SL, [search_row()]))
    return stage(tmp_path, data, out="k", kind=Kind.RULE_REGISTER)  # search log declared as rules


def test_kind_mismatch_records_stay_unvalidated(tmp_path: Path) -> None:
    out = _kind_mismatch(tmp_path)
    plan = build_load_plan(snapshot(out))
    assert all(
        r["disposition"] == "quarantined" and r["normalized"] == {} for r in plan.record_rows
    )

    edit_jsonl(out, "quarantine.jsonl", lambda rs: rs[0]["normalized"].update({"Country": "x"}))
    assert _rejected(out).code == "normalized_mismatch"


def test_kind_mismatch_must_agree_with_the_header_profile(tmp_path: Path) -> None:
    out = _kind_mismatch(tmp_path)

    def hide(profile: dict[str, Any]) -> None:
        f = profile["files"][0]
        f["file_issues"] = [i for i in f["file_issues"] if i["code"] != "kind_header_mismatch"]

    edit_json(out, "profile.json", hide)
    assert _rejected(out).code == "header_profile_inconsistent"


# --- fields, cells and keys -----------------------------------------------------------------
def test_fields_must_partition_the_raw_cells(tmp_path: Path) -> None:
    from water_alloc.canonical import canonical_json, sha256_text

    out = stage(tmp_path, derived_synthetic_rules(), out="p")

    def rewrite(records: Records) -> None:
        record = _by_ordinal(records, 2)
        record["fields"]["Source Location"] = "Article 99 (edited)"
        record["content_sha256"] = sha256_text(
            canonical_json({"fields": record["fields"], "extra": record["extra"]})
        )

    edit_jsonl(out, "staged.jsonl", rewrite)
    assert _rejected(out).code == "field_mapping_inconsistent"


def test_legacy_keys_must_recompute(tmp_path: Path) -> None:
    out = stage(tmp_path, derived_synthetic_rules(), out="l")
    edit_jsonl(
        out,
        "staged.jsonl",
        lambda rs: _by_ordinal(rs, 2)["legacy_keys"].update({"Country": "Elsewhere"}),
    )
    assert _rejected(out).code == "legacy_keys_mismatch"


# --- every existing supported M0 output is accepted --------------------------------------------
def test_all_demo_inputs_and_kinds_are_accepted(tmp_path: Path) -> None:
    paths = write_demo_inputs(tmp_path / "in")
    specs = [
        InputSpec(Kind.RULE_REGISTER, "Register A", paths["register_a"]),
        InputSpec(Kind.RULE_REGISTER, "Register B", paths["register_b"], "cp1252"),
        InputSpec(Kind.SEARCH_LOG, "Search Log", paths["search_log"]),
        InputSpec(Kind.HISTORICAL_SOURCE_LOG, "Historical Log", paths["historical"]),
    ]
    run_import(specs, tmp_path / "out")
    plan = build_load_plan(snapshot(tmp_path / "out"))
    codes = {i["code"] for i in plan.issue_rows}
    # The demo exercises batch-level checks, vocabulary, formulas and dates.
    assert {
        "rule_id_duplicate_in_sheet",
        "rule_id_cross_sheet_collision",
        "date_ambiguous",
    } <= codes
    assert {r["sheet"] for r in plan.record_rows} == {s.sheet for s in specs}


def test_682_siblings_and_declared_reading_are_accepted(tmp_path: Path) -> None:
    from synthetic import sibling_rows

    build_load_plan(snapshot(stage(tmp_path, rules_csv(sibling_rows()), out="s")))
    build_load_plan(
        snapshot(stage(tmp_path, derived_synthetic_rules(), out="d", date_format="%d/%m/%Y"))
    )
