"""Record dispositions, header handling, collisions and preservation of originals."""

from __future__ import annotations

import pytest

from water_alloc.contracts.model import Kind
from water_alloc.identity import import_record_id
from water_alloc.legacy_import.pipeline import read_page
from water_alloc.legacy_import.profile import build_profile

from conftest import Stager
from synthetic import (
    EVIDENCE,
    HL,
    RR,
    SL,
    csv_bytes,
    dict_rows,
    historical_row,
    rule_row,
    rules_csv,
    search_row,
    sibling_rows,
)


def test_empty_padding_is_counted_not_staged(stager: Stager) -> None:
    rows = dict_rows(RR, [rule_row()])
    rows.insert(0, [""] * len(RR))
    rows.extend([[""] * len(RR), []])
    out = stager.one(Kind.RULE_REGISTER, csv_bytes(RR, rows))
    assert len(out.records) == 1
    assert out.results[0].padding_ordinals == [1, 3, 4]
    assert out.records[0]["ordinal"] == 2  # ordinals count physical records, padding included


def test_whitespace_only_row_is_not_silently_discarded(stager: Stager) -> None:
    rows = [[" "] + [""] * (len(RR) - 1)]
    out = stager.one(Kind.RULE_REGISTER, csv_bytes(RR, rows))
    assert len(out.quarantined) == 1
    assert out.quarantined[0]["raw_cells"][0] == " "


def test_partial_record_is_quarantined_and_recoverable(stager: Stager) -> None:
    partial = ["10", "", "", "", "Spain"] + [""] * (len(RR) - 5)
    out = stager.one(Kind.RULE_REGISTER, csv_bytes(RR, [partial]))
    record = out.quarantined[0]
    assert record["raw_cells"] == partial
    assert record["fields"]["Rule ID"] == "10"
    blank_errors = {
        i["field"]
        for i in record["issues"]
        if i["code"] == "mandatory_blank" and i["severity"] == "error"
    }
    assert "Exact Original-Language Evidence" in blank_errors
    assert "Translation Status" not in blank_errors  # warn-level field


def test_search_log_with_optional_and_conditional_blanks_is_staged(stager: Stager) -> None:
    rows = [
        search_row(
            **{
                "Country Search Status": "In Progress",
                "AI Discovery Date": "",
                "Final Discovery Chat Link": "",
                "Chat Link Last Updated": "",
                "Approximate Search Time (hours)": "",
            }
        ),
        search_row(**{"Country": "Greece", "Country Search Status": ""}),
    ]
    out = stager.one(Kind.SEARCH_LOG, csv_bytes(SL, dict_rows(SL, rows)))
    assert len(out.staged) == 2
    assert not out.quarantined


def test_malformed_csv_fragment_is_quarantined_and_following_rows_survive(stager: Stager) -> None:
    good = rules_csv([rule_row(**{"Rule ID": "1"}), rule_row(**{"Rule ID": "2"})])
    header, first, second = good.split(b"\r\n")[:3]
    data = b"\r\n".join([header, first, b'3,"broken"quote,x', second, b""])
    out = stager.one(Kind.RULE_REGISTER, data)
    fragments = [r for r in out.records if r["fields"] is None]
    assert len(fragments) == 1
    assert fragments[0]["raw_text"] == '3,"broken"quote,x\r\n'
    assert fragments[0]["disposition"] == "quarantined"
    assert [r["fields"]["Rule ID"] for r in out.staged] == ["1", "2"]


def test_short_and_long_rows(stager: Stager) -> None:
    full = dict_rows(RR, [rule_row()])[0]
    rows = [full[:-2], [*full, "", ""], [*full, "stray"]]
    out = stager.one(Kind.RULE_REGISTER, csv_bytes(RR, rows))
    short, trailing, long = out.records
    assert "cell_count_short" in out.codes(short)
    assert short["fields"]["Review Flag"] is None
    assert trailing["disposition"] == "staged"
    assert "trailing_blank_cells" in out.codes(trailing)
    assert "cell_count_long" in out.codes(long)
    assert long["extra"] == {"__overflow_24": "stray"}


def test_missing_and_unexpected_columns(stager: Stager) -> None:
    header = [h for h in RR if h != "Review Flag"] + ["Mentor Note"]
    row = rule_row()
    data = csv_bytes(header, [[row.get(h, "checked =A1") for h in header]])
    out = stager.one(Kind.RULE_REGISTER, data)
    assert {"header_missing_column", "unexpected_column"} <= out.file_codes()
    record = out.records[0]
    assert record["fields"]["Review Flag"] is None
    assert record["extra"] == {"Mentor Note": "checked =A1"}
    assert record["disposition"] == "staged"  # Review Flag is warn-level when absent


def test_reordered_columns_and_known_alias(stager: Stager) -> None:
    header = list(reversed(SL))
    header[header.index("AQUALEX/FAOLEX Cross-Check")] = "AQUALEX Cross-Check"
    row = search_row()
    row["AQUALEX Cross-Check"] = row.pop("AQUALEX/FAOLEX Cross-Check")
    out = stager.one(Kind.SEARCH_LOG, csv_bytes(header, dict_rows(header, [row])))
    assert {"header_order_differs", "header_alias_used"} <= out.file_codes()
    assert out.records[0]["fields"]["AQUALEX/FAOLEX Cross-Check"] == "Yes"


def test_historical_header_cannot_be_staged_as_rule_register(stager: Stager) -> None:
    data = csv_bytes(HL, dict_rows(HL, [historical_row()]))
    out = stager.one(Kind.RULE_REGISTER, data)
    assert "kind_header_mismatch" in out.file_codes()
    assert not out.staged
    assert out.quarantined[0]["normalized"] == {}


def test_within_and_cross_sheet_rule_id_collisions(stager: Stager) -> None:
    sheet_a = rules_csv([rule_row(**{"Rule ID": "7"}), rule_row(**{"Rule ID": "7"})])
    sheet_b = rules_csv([rule_row(**{"Rule ID": "7", "Country": "Iraq"})])
    out = stager.many(
        [
            stager.spec(Kind.RULE_REGISTER, sheet_a, "Register 1"),
            stager.spec(Kind.RULE_REGISTER, sheet_b, "Register 2"),
        ]
    )
    a1, a2, b1 = out.records
    assert {"rule_id_duplicate_in_sheet", "rule_id_cross_sheet_collision"} <= out.codes(a1)
    assert "rule_id_duplicate_in_sheet" not in out.codes(b1)
    assert "rule_id_cross_sheet_collision" in out.codes(b1)
    assert len({a1["import_record_id"], a2["import_record_id"], b1["import_record_id"]}) == 3
    assert all(r["disposition"] == "staged" for r in out.records)  # collisions never merge or drop


def test_multilingual_evidence_preserved_exactly(stager: Stager) -> None:
    rows = [
        rule_row(**{"Rule ID": str(i + 1), "Exact Original-Language Evidence": text})
        for i, text in enumerate(EVIDENCE.values())
    ]
    out = stager.one(Kind.RULE_REGISTER, rules_csv(rows))
    stored = [r["fields"]["Exact Original-Language Evidence"] for r in out.staged]
    assert stored == list(EVIDENCE.values())
    profile = build_profile("batch", "m0.1", out.results, out.records)
    assert {"Arabic", "Hebrew", "Han", "Latin-extended"} <= set(profile["evidence_scripts"])


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])
def test_original_evidence_preservation(stager: Stager, encoding: str) -> None:
    evidence = '  «Artículo 8»\u00a0: "7.000 metros cúbicos"\r\n– 50 hm³ ‰  '
    if encoding == "utf-8":
        evidence += " e\u0301 \u200f" + EVIDENCE["Hebrew"]  # non-NFC and an RTL mark
    row = rule_row(**{"Exact Original-Language Evidence": evidence, "Allocative Value": "7.000 m³"})
    data = rules_csv([row], encoding=encoding)
    out = stager.one(Kind.RULE_REGISTER, data, encoding=encoding)
    record = out.records[0]
    assert record["fields"]["Exact Original-Language Evidence"] == evidence
    assert record["fields"]["Allocative Value"] == "7.000 m³"
    location = record["location"]
    raw_bytes = data[location["byte_start"] : location["byte_end"]]
    assert evidence.replace('"', '""').encode(encoding) in raw_bytes


def test_682_sibling_outcomes_have_stable_identity_order_and_pagination(stager: Stager) -> None:
    data = rules_csv(sibling_rows(682))
    first = stager.one(Kind.RULE_REGISTER, data, sheet="Register 2")
    second = stager.one(Kind.RULE_REGISTER, data, sheet="Register 2")
    assert len(first.staged) == 682
    ids = [r["import_record_id"] for r in first.staged]
    assert ids == [r["import_record_id"] for r in second.staged]
    assert len(set(ids)) == 682
    assert [r["ordinal"] for r in first.staged] == list(range(1, 683))
    assert {r["fields"]["Provision ID"] for r in first.staged} == {"Demo_WaterRules_P44"}

    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = read_page(first.staged, 50, cursor)
        seen.extend(r["import_record_id"] for r in page.records)
        pages += 1
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert seen == ids
    assert pages == 14

    profile = build_profile("batch", "m0.1", first.results, first.records)
    assert profile["provision_groups"]["largest"][0]["rows"] == 682


def test_import_record_id_identifies_a_file_version_not_a_rule(stager: Stager) -> None:
    original = rules_csv([rule_row()])
    edited = rules_csv([rule_row(**{"Allocative Value": "25%"})])
    a = stager.one(Kind.RULE_REGISTER, original).records[0]
    b = stager.one(Kind.RULE_REGISTER, edited).records[0]
    assert a["import_record_id"] != b["import_record_id"]
    assert a["persistent_rule_uuid"] is None and b["persistent_rule_uuid"] is None
    assert a["legacy_keys"] == b["legacy_keys"]
    assert a["import_record_id"] == import_record_id(a["source_file_sha256"], "Sheet", 1)
