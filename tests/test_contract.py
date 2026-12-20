"""The repository contract is the single authority and stays in sync with the kit."""

from __future__ import annotations

import json

from water_alloc.contracts.model import CONTRACT, Kind
from water_alloc.export.csv_writer import render_csv

from conftest import KIT


def test_kit_sections_are_identical_to_the_reference_contract() -> None:
    kit = json.loads((KIT / "contracts.json").read_text(encoding="utf-8"))
    for section in CONTRACT.raw["kit_sections"]:
        assert CONTRACT.raw[section] == kit[section], section


def test_header_counts_are_23_16_11_and_unique() -> None:
    expected = {Kind.RULE_REGISTER: 23, Kind.SEARCH_LOG: 16, Kind.HISTORICAL_SOURCE_LOG: 11}
    for kind, count in expected.items():
        headers = CONTRACT.headers(kind)
        assert len(headers) == len(set(headers)) == count


def test_every_field_has_a_level_type_and_legacy_policy() -> None:
    for kind in Kind:
        specs = CONTRACT.fields(kind)
        assert [s.name for s in specs] == CONTRACT.headers(kind)
        for spec in specs:
            assert spec.level in {"mandatory", "conditional", "optional"}
            assert spec.legacy_blank in {"quarantine", "warn"}
            if spec.type == "vocab":
                assert CONTRACT.allowed(spec.name), spec.name


def test_search_log_distinguishes_optional_and_conditional_fields() -> None:
    levels = {s.name: s.level for s in CONTRACT.fields(Kind.SEARCH_LOG)}
    assert levels["Final Discovery Chat Link"] == "optional"
    assert levels["AI Discovery Date"] == "conditional"
    assert levels["Country"] == "mandatory"


def test_header_only_export_matches_kit_templates_byte_for_byte() -> None:
    names = {
        Kind.RULE_REGISTER: "RuleRegister.csv",
        Kind.SEARCH_LOG: "SearchLog.csv",
        Kind.HISTORICAL_SOURCE_LOG: "HistoricalSourceLog.csv",
    }
    for kind, name in names.items():
        assert render_csv(kind, []) == (KIT / "templates" / name).read_bytes()
