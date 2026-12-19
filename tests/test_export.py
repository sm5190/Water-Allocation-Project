"""Deterministic export, re-import round trips, the strict gate and the kind guard."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from water_alloc.contracts.model import Kind
from water_alloc.export.csv_writer import (
    ExportBlockedError,
    HistoricalRecordRejectedError,
    KindMismatchError,
    export_records,
    render_csv,
    require_kind,
    select_records,
)
from water_alloc.legacy_import.pipeline import load_records, run_import
from water_alloc.legacy_import.reader import read_csv_bytes
from water_alloc.legacy_import.stager import InputSpec

from conftest import KIT, Stager
from synthetic import EVIDENCE, RR, historical_row, rule_row, rules_csv, write_demo_inputs


def test_synthetic_rules_round_trip_is_byte_identical(stager: Stager) -> None:
    original = (KIT / "SyntheticRules.csv").read_bytes()
    assert original.count(b"\r\n") == 3  # the kit fixture uses CRLF
    out = stager.one(Kind.RULE_REGISTER, original)
    assert len(out.staged) == 2
    data, report = export_records(Kind.RULE_REGISTER, out.staged)
    assert data == original
    assert report["strict_validation"] == "passed"


def test_export_reimport_preserves_multilingual_multiline_quoted_evidence(stager: Stager) -> None:
    tricky = 'Art. 8: "cita" con, coma\r\nsegunda línea\nתיאור ' + EVIDENCE["Chinese"]
    rows = [
        rule_row(**{"Rule ID": str(i + 1), "Exact Original-Language Evidence": v})
        for i, v in enumerate([*EVIDENCE.values(), tricky])
    ]
    first = stager.one(Kind.RULE_REGISTER, rules_csv(rows))
    exported, _ = export_records(Kind.RULE_REGISTER, first.staged)
    second = stager.one(Kind.RULE_REGISTER, exported)
    assert [r["fields"] for r in second.staged] == [r["fields"] for r in first.staged]
    again, _ = export_records(Kind.RULE_REGISTER, second.staged)
    assert again == exported


def test_export_is_crlf_utf8_and_optional_bom() -> None:
    plain = render_csv(Kind.RULE_REGISTER, [rule_row()])
    assert plain.endswith(b"\r\n") and not plain.startswith(b"\xef\xbb\xbf")
    with_bom = render_csv(Kind.RULE_REGISTER, [rule_row()], bom=True)
    assert with_bom == b"\xef\xbb\xbf" + plain


def test_formula_like_cells_are_reported_and_exported_unchanged(stager: Stager) -> None:
    row = rule_row(
        **{
            "Allocative Value": "=SUM(A1:A2)",
            "Area Name": "+A1*2",
            "Exact Original-Language Evidence": "+34 hm³",
        }
    )
    out = stager.one(Kind.RULE_REGISTER, rules_csv([row]))
    data, report = export_records(Kind.RULE_REGISTER, out.staged)
    assert {c["field"] for c in report["formula_like_cells"]} == {"Allocative Value", "Area Name"}
    assert {c["field"] for c in report["signed_numeric_cells"]} == {
        "Exact Original-Language Evidence"
    }
    reread = read_csv_bytes(data).records[1].cells
    assert reread is not None
    assert reread[RR.index("Allocative Value")] == "=SUM(A1:A2)"
    assert reread[RR.index("Area Name")] == "+A1*2"
    assert reread[RR.index("Exact Original-Language Evidence")] == "+34 hm³"


@pytest.mark.parametrize("bom", [False, True])
def test_each_encoding_mode_is_deterministic_and_round_trips(stager: Stager, bom: bool) -> None:
    rows = [
        rule_row(**{"Rule ID": str(i + 1), "Exact Original-Language Evidence": v})
        for i, v in enumerate(EVIDENCE.values())
    ]
    staged = stager.one(Kind.RULE_REGISTER, rules_csv(rows)).staged
    first, report = export_records(Kind.RULE_REGISTER, staged, bom=bom)
    second, _ = export_records(Kind.RULE_REGISTER, staged, bom=bom)
    assert first == second
    assert report["bom"] is bom
    assert first.startswith(b"\xef\xbb\xbf") is bom
    reimported = stager.one(Kind.RULE_REGISTER, first).staged
    assert [r["fields"] for r in reimported] == [r["fields"] for r in staged]


def test_strict_gate_blocks_legacy_problems_unless_snapshot_requested(stager: Stager) -> None:
    rows = [rule_row(**{"Source Location": "Article 9"}), rule_row(**{"Rule ID": "1"})]
    out = stager.one(Kind.RULE_REGISTER, rules_csv(rows))
    assert len(out.staged) == 2  # legacy mode: warnings only
    with pytest.raises(ExportBlockedError) as blocked:
        export_records(Kind.RULE_REGISTER, out.staged)
    codes = {e["code"] for e in blocked.value.report["strict_errors"]}
    assert codes == {"pdf_page_missing", "rule_id_duplicate_in_sheet"}
    data, report = export_records(Kind.RULE_REGISTER, out.staged, legacy_snapshot=True)
    assert report["strict_validation"] == "skipped (legacy snapshot)"
    assert data.count(b"\r\n") == 3


def test_historical_record_is_rejected_from_the_rule_register_path(stager: Stager) -> None:
    from synthetic import HL, csv_bytes, dict_rows

    out = stager.one(Kind.HISTORICAL_SOURCE_LOG, csv_bytes(HL, dict_rows(HL, [historical_row()])))
    historical = out.staged
    assert historical[0]["kind"] == "historical_source_log"
    with pytest.raises(HistoricalRecordRejectedError):
        require_kind(historical, Kind.RULE_REGISTER)
    with pytest.raises(HistoricalRecordRejectedError):
        export_records(Kind.RULE_REGISTER, historical)
    with pytest.raises(HistoricalRecordRejectedError):
        select_records(historical, Kind.RULE_REGISTER, sheet="Sheet")
    assert select_records(historical, Kind.RULE_REGISTER) == []
    data, _ = export_records(Kind.HISTORICAL_SOURCE_LOG, historical)
    assert data.count(b"\r\n") == 2


def test_other_kind_mismatch_is_rejected(stager: Stager) -> None:
    out = stager.one(Kind.RULE_REGISTER, rules_csv([rule_row()]))
    with pytest.raises(KindMismatchError):
        export_records(Kind.SEARCH_LOG, out.staged)


def test_demo_staging_exports_each_kind_separately(tmp_path: Path) -> None:
    paths = write_demo_inputs(tmp_path / "in")
    run_import(
        [
            InputSpec(Kind.RULE_REGISTER, "Register A", paths["register_a"]),
            InputSpec(Kind.SEARCH_LOG, "Search Log", paths["search_log"]),
            InputSpec(Kind.HISTORICAL_SOURCE_LOG, "Historical Log", paths["historical"]),
        ],
        tmp_path / "out",
    )
    records = load_records(tmp_path / "out")
    rules = select_records(records, Kind.RULE_REGISTER)
    assert {r["kind"] for r in rules} == {"rule_register"}
    data, _ = export_records(Kind.RULE_REGISTER, rules, legacy_snapshot=True)
    assert data.splitlines()[0].decode() == ",".join(RR)


# Property test: any text survives export -> import -> export unchanged.
_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    max_size=40,
)


@settings(
    max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(values=st.lists(st.tuples(_text, _text, _text), min_size=1, max_size=5))
def test_property_export_import_round_trip(
    stager: Stager, values: list[tuple[str, str, str]]
) -> None:
    rows: list[dict[str, Any]] = []
    for i, (evidence, value, area) in enumerate(values):
        row = rule_row(**{"Rule ID": str(i + 1)})
        row.update(
            {
                "Exact Original-Language Evidence": evidence,
                "Allocative Value": value,
                "Area Name": area,
            }
        )
        rows.append({"kind": "rule_register", "import_record_id": f"r{i}", "fields": row})
    exported, _ = export_records(Kind.RULE_REGISTER, rows, legacy_snapshot=True)
    out = stager.one(Kind.RULE_REGISTER, exported)
    assert [r["fields"] for r in out.records] == [r["fields"] for r in rows]
    again, _ = export_records(Kind.RULE_REGISTER, out.records, legacy_snapshot=True)
    assert again == exported
