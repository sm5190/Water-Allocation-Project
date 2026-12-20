"""Field and record rules in legacy and strict modes. Values are never altered."""

from __future__ import annotations

import pytest

from water_alloc.contracts.model import Kind
from water_alloc.contracts.validation import (
    ISSUE_CATEGORY,
    ISSUE_SEVERITY,
    classify_date,
    is_formula_like,
    is_signed_numeric,
    validate_date_format,
    validate_record,
)

from synthetic import historical_row, rule_row, search_row


def codes(kind: Kind, row: dict[str, str], mode: str = "legacy") -> dict[str, str]:
    issues, _ = validate_record(kind, dict(row), "strict" if mode == "strict" else "legacy")
    return {issue.code: issue.severity for issue in issues}


def test_valid_rows_have_no_errors_or_warnings_in_strict_mode() -> None:
    for kind, row in (
        (Kind.RULE_REGISTER, rule_row()),
        (Kind.SEARCH_LOG, search_row()),
        (Kind.HISTORICAL_SOURCE_LOG, historical_row()),
    ):
        assert codes(kind, row, "strict") == {}, kind


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-19", (("2026-12-19"), None)),
        ("2026-02-30", (None, "date_invalid")),
        ("03/04/2026", (None, "date_ambiguous")),
        ("4.3.2026", (None, "date_ambiguous")),
        ("13/04/2026", (None, "date_non_iso")),
        ("2026/12/19", (None, "date_non_iso")),
        ("19 December 2026", (None, "date_non_iso")),
        ("46010", (None, "date_non_iso")),
        ("2026-9-1", (None, "date_non_iso")),
    ],
)
def test_date_classification(value: str, expected: tuple[str | None, str | None]) -> None:
    assert classify_date(value) == expected


def test_ambiguous_and_non_iso_dates_are_errors_and_not_converted() -> None:
    for value, code in (("03/04/2026", "date_ambiguous"), ("2026/12/19", "date_non_iso")):
        row = rule_row(**{"Entry Date": value})
        issues, normalized = validate_record(Kind.RULE_REGISTER, dict(row), "legacy")
        assert {i.code: i.severity for i in issues}[code] == "error"
        assert "Entry Date" not in normalized
        assert row["Entry Date"] == value


def test_missing_pdf_viewer_page() -> None:
    row = rule_row(**{"Source Location": "Article 9 | printed p. 4"})
    assert codes(Kind.RULE_REGISTER, row) == {"pdf_page_missing": "warning"}
    assert codes(Kind.RULE_REGISTER, row, "strict") == {"pdf_page_missing": "error"}


def test_web_only_source_does_not_require_pdf_page() -> None:
    row = rule_row(**{"Source File": "N/A", "Source Location": "Section 3 heading"})
    assert "pdf_page_missing" not in codes(Kind.RULE_REGISTER, row, "strict")


def test_unknown_legacy_vocabulary_is_preserved_and_reported_but_strict_rejects_it() -> None:
    unknown = rule_row(**{"Water Source": "Acequia tradicional"})
    issues, normalized = validate_record(Kind.RULE_REGISTER, dict(unknown), "legacy")
    assert [(i.code, i.severity) for i in issues] == [("vocab_unknown", "warning")]
    assert "Water Source" not in normalized  # never translated or mapped to a controlled value
    assert unknown["Water Source"] == "Acequia tradicional"
    assert codes(Kind.RULE_REGISTER, unknown, "strict")["vocab_unknown"] == "error"
    variant = rule_row(**{"Rule Force / Status": "mandatory  Wording"})
    issues, normalized = validate_record(Kind.RULE_REGISTER, dict(variant), "legacy")
    assert [i.code for i in issues] == ["vocab_variant"]
    assert "Rule Force / Status" not in normalized


def test_periodicity_other_requires_a_specified_time_basis() -> None:
    bare = rule_row(**{"Periodicity": "Other"})
    assert "vocab_unknown" in codes(Kind.RULE_REGISTER, bare)
    specified = rule_row(**{"Periodicity": "Other: biennial"})
    assert codes(Kind.RULE_REGISTER, specified, "strict") == {}


def test_nonnumeric_priority_is_valid() -> None:
    row = rule_row(
        **{
            "Allocative Action": "prioritize",
            "Allocative Value": "Not stated",
            "Condition / Trigger": "N/A",
            "Periodicity": "Ongoing",
            "Plain-Language Rule Description": "Domestic supply has priority.",
            "Exact Original-Language Evidence": "El abastecimiento tendrá prioridad.",
        }
    )
    assert codes(Kind.RULE_REGISTER, row, "strict") == {}


def test_missing_implementation_information_is_recognised_not_flagged() -> None:
    row = rule_row(
        **{
            "Plain-Language Rule Description": (
                "During Alert, irrigation allocation is reduced by 20%. Additional information "
                "needed: baseline irrigation allocation to which the reduction applies."
            )
        }
    )
    assert codes(Kind.RULE_REGISTER, row, "strict") == {"additional_info_needed": "info"}
    misplaced = rule_row(**{"Allocative Value": "20% (Additional information needed: baseline)"})
    assert codes(Kind.RULE_REGISTER, misplaced, "strict")["additional_info_misplaced"] == "error"


def test_unclear_requires_needs_review() -> None:
    row = rule_row(**{"Condition / Trigger": "Unclear"})
    assert codes(Kind.RULE_REGISTER, row) == {"unclear_without_needs_review": "warning"}
    flagged = rule_row(**{"Condition / Trigger": "Unclear", "Review Flag": "Needs Review"})
    assert codes(Kind.RULE_REGISTER, flagged, "strict") == {}


def test_formula_like_values_are_reported_without_change() -> None:
    row = rule_row(**{"Allocative Value": "-A1*2", "Exact Original-Language Evidence": "=1+1"})
    issues, _ = validate_record(Kind.RULE_REGISTER, dict(row), "strict")
    assert {(i.code, i.field, i.severity) for i in issues} == {
        ("formula_like", "Allocative Value", "warning"),
        ("formula_like", "Exact Original-Language Evidence", "warning"),
    }
    assert row["Exact Original-Language Evidence"] == "=1+1"


@pytest.mark.parametrize(
    "value",
    ["-20%", "-20 %", "+34 hm³", "-7.000 metros cúbicos", "-5 m³/s", "-0,5", "+15% of flow"],
)
def test_legitimate_negative_allocation_values_are_not_formulas(value: str) -> None:
    assert is_signed_numeric(value)
    assert not is_formula_like(value)
    row = rule_row(**{"Allocative Value": value})
    issues, _ = validate_record(Kind.RULE_REGISTER, dict(row), "strict")
    assert [(i.code, i.severity) for i in issues] == [("signed_numeric_value", "info")]
    assert row["Allocative Value"] == value


@pytest.mark.parametrize(
    "value",
    ["=SUM(A1:A2)", "-1+2", "-A1", "+A1*2", "-1/2", "@cmd", "-SUM(A1)", "- Los usuarios", "\t5"],
)
def test_suspicious_expressions_remain_formula_like(value: str) -> None:
    assert is_formula_like(value)
    assert not is_signed_numeric(value)


@pytest.mark.parametrize(
    ("raw", "date_format", "iso"),
    [
        ("9/28/2026", "%m/%d/%Y", "2026-09-28"),
        ("09/28/2026", "%m/%d/%Y", "2026-09-28"),
        ("03/04/2026", "%m/%d/%Y", "2026-03-04"),
        ("03/04/2026", "%d/%m/%Y", "2026-04-03"),
        ("28.09.2026", "%d.%m.%Y", "2026-09-28"),
        ("2026-09-28", "%m/%d/%Y", "2026-09-28"),  # ISO is always accepted as ISO
    ],
)
def test_declared_legacy_date_format_normalizes_and_preserves_raw(
    raw: str, date_format: str, iso: str
) -> None:
    row = rule_row(**{"Entry Date": raw})
    issues, normalized = validate_record(
        Kind.RULE_REGISTER, dict(row), "legacy", date_format=date_format
    )
    assert normalized["Entry Date"] == iso
    assert row["Entry Date"] == raw
    expected = [] if raw == iso else [("date_declared_format", "info")]
    assert [(i.code, i.severity) for i in issues] == expected


def test_declared_format_mismatch_is_an_error_not_a_guess() -> None:
    row = rule_row(**{"Entry Date": "28/09/2026"})
    issues, normalized = validate_record(
        Kind.RULE_REGISTER, dict(row), "legacy", date_format="%m/%d/%Y"
    )
    assert [(i.code, i.severity) for i in issues] == [("date_invalid", "error")]
    assert "Entry Date" not in normalized


def test_undeclared_ambiguous_date_is_never_guessed() -> None:
    row = rule_row(**{"Entry Date": "03/04/2026"})
    issues, normalized = validate_record(Kind.RULE_REGISTER, dict(row), "legacy")
    assert [(i.code, i.severity) for i in issues] == [("date_ambiguous", "error")]
    assert "Entry Date" not in normalized


def test_strict_mode_refuses_legacy_date_formats() -> None:
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        validate_record(Kind.RULE_REGISTER, dict(rule_row()), "strict", date_format="%m/%d/%Y")
    assert codes(Kind.RULE_REGISTER, rule_row(**{"Entry Date": "9/28/2026"}), "strict") == {
        "date_non_iso": "error"
    }


def test_unsupported_date_format_is_refused() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        validate_date_format("%y/%m/%d")


def test_chat_link_optional_in_legacy_but_unresolved_for_publication() -> None:
    row = search_row(**{"Final Discovery Chat Link": "", "Chat Link Last Updated": ""})
    legacy, _ = validate_record(Kind.SEARCH_LOG, dict(row), "legacy")
    assert {(i.code, i.severity) for i in legacy} == {("discovery_provenance_unresolved", "info")}
    strict, normalized = validate_record(Kind.SEARCH_LOG, dict(row), "strict")
    assert {(i.code, i.field, i.severity) for i in strict} == {
        ("discovery_provenance_unresolved", "Final Discovery Chat Link", "error"),
        ("discovery_provenance_unresolved", "Chat Link Last Updated", "error"),
    }
    assert "Final Discovery Chat Link" not in normalized
    assert strict[0].to_json()["category"] == "unresolved_requirement"
    in_progress = search_row(
        **{
            "Country Search Status": "In Progress",
            "Final Discovery Chat Link": "",
            "Chat Link Last Updated": "",
        }
    )
    assert "discovery_provenance_unresolved" not in codes(Kind.SEARCH_LOG, in_progress, "strict")


def test_every_issue_code_has_a_category() -> None:
    allowed = {
        "structural",
        "legacy_inconsistency",
        "research_uncertainty",
        "unresolved_requirement",
        "observation",
    }
    assert set(ISSUE_SEVERITY) | {"mandatory_blank"} == set(ISSUE_CATEGORY)
    assert set(ISSUE_CATEGORY.values()) <= allowed
    assert ISSUE_CATEGORY["csv_parse_error"] == "structural"
    assert ISSUE_CATEGORY["vocab_unknown"] == "legacy_inconsistency"
    assert ISSUE_CATEGORY["additional_info_needed"] == "research_uncertainty"


def test_rule_id_and_provision_id_formats() -> None:
    assert codes(Kind.RULE_REGISTER, rule_row(**{"Rule ID": "12.0"})) == {
        "rule_id_not_positive_integer": "warning"
    }
    assert codes(Kind.RULE_REGISTER, rule_row(**{"Provision ID": "Art. 60.2"})) == {
        "provision_id_format": "warning"
    }


def test_legacy_blank_policy_distinguishes_quarantine_and_warning_fields() -> None:
    row = rule_row(**{"Exact Original-Language Evidence": "", "Translation Status": ""})
    issues, _ = validate_record(Kind.RULE_REGISTER, dict(row), "legacy")
    by_field = {i.field: i.severity for i in issues if i.code == "mandatory_blank"}
    assert by_field == {
        "Exact Original-Language Evidence": "error",
        "Translation Status": "warning",
    }


def test_search_log_optional_and_conditional_fields() -> None:
    in_progress = search_row(
        **{
            "Country Search Status": "In Progress",
            "AI Discovery Date": "",
            "Exact AI Model": "",
            "Final Discovery Chat Link": "",
            "Chat Link Last Updated": "",
            "Approximate Search Time (hours)": "",
        }
    )
    assert codes(Kind.SEARCH_LOG, in_progress, "strict") == {}
    complete = search_row(**{"Exact AI Model": "", "Final AI Gap-Check Completed": "No"})
    assert codes(Kind.SEARCH_LOG, complete) == {
        "conditional_blank": "warning",
        "completion_predicate_unmet": "warning",
    }
    assert codes(Kind.SEARCH_LOG, complete, "strict") == {
        "conditional_blank": "error",
        "completion_predicate_unmet": "error",
    }


def test_search_log_blank_status_means_unknown_not_quarantine() -> None:
    row = search_row(**{"Country Search Status": ""})
    issues, _ = validate_record(Kind.SEARCH_LOG, dict(row), "legacy")
    assert [(i.code, i.severity) for i in issues] == [("mandatory_blank", "warning")]


def test_search_log_issue_flag_consistency() -> None:
    row = search_row(**{"Important Unresolved Source Issue": "Yes"})
    assert codes(Kind.SEARCH_LOG, row) == {"issue_flag_inconsistent": "warning"}
    ok = search_row(
        **{
            "Important Unresolved Source Issue": "Yes",
            "Unresolved Source Issue Type": "Access",
            "Unresolved Source Issue Notes": "Official plan link inaccessible; copy saved.",
        }
    )
    assert codes(Kind.SEARCH_LOG, ok, "strict") == {}


def test_historical_operative_dates() -> None:
    assert codes(Kind.HISTORICAL_SOURCE_LOG, historical_row(**{"Operative To": "2001-07-24"})) == {}
    bad = historical_row(**{"Operative From": "mid-1990s"})
    assert codes(Kind.HISTORICAL_SOURCE_LOG, bad) == {"operative_date_format": "warning"}


def test_absent_column_is_distinguished_from_blank() -> None:
    fields: dict[str, str | None] = dict(rule_row())
    fields["Review Flag"] = None
    issues, _ = validate_record(Kind.RULE_REGISTER, fields, "legacy")
    assert [(i.code, i.detail) for i in issues] == [("mandatory_blank", "column absent")]
