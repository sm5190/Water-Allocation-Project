"""Load the single authoritative contract (contracts/contract.json).

The `headers`, `allowed` and `additional_allowed_patterns` sections are copied
verbatim from water-allocation-context/design/contracts.json; a test keeps them
in sync. The `fields`, `conditional_rules` and `header_aliases` sections are
M0 engineering extensions documented in docs/m0-import-and-contracts.md.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from importlib import resources
from typing import Any, Literal, cast

from water_alloc.canonical import sha256_bytes

Level = Literal["mandatory", "conditional", "optional"]
LegacyBlank = Literal["quarantine", "warn"]


class Kind(StrEnum):
    """The three separate workbook exports. They never share a processing path."""

    RULE_REGISTER = "rule_register"
    SEARCH_LOG = "search_log"
    HISTORICAL_SOURCE_LOG = "historical_source_log"

    @property
    def contract_key(self) -> str:
        return _CONTRACT_KEYS[self]


_CONTRACT_KEYS = {
    Kind.RULE_REGISTER: "RuleRegister",
    Kind.SEARCH_LOG: "SearchLog",
    Kind.HISTORICAL_SOURCE_LOG: "HistoricalSourceLog",
}


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type: str
    level: Level
    legacy_blank: LegacyBlank


@dataclass(frozen=True)
class Contract:
    version: str
    sha256: str
    raw: dict[str, Any]

    def headers(self, kind: Kind) -> list[str]:
        return list(cast(list[str], self.raw["headers"][kind.contract_key]))

    def fields(self, kind: Kind) -> list[FieldSpec]:
        specs = cast(dict[str, dict[str, str]], self.raw["fields"][kind.contract_key])
        return [
            FieldSpec(
                name=name,
                type=spec["type"],
                level=cast(Level, spec["level"]),
                legacy_blank=cast(LegacyBlank, spec["legacy_blank"]),
            )
            for name, spec in specs.items()
        ]

    def allowed(self, field: str) -> list[str] | None:
        values = cast(dict[str, list[str]], self.raw["allowed"]).get(field)
        return list(values) if values is not None else None

    def allowed_pattern(self, field: str) -> re.Pattern[str] | None:
        pattern = cast(dict[str, str], self.raw["additional_allowed_patterns"]).get(field)
        return re.compile(pattern) if pattern is not None else None

    def header_aliases(self, kind: Kind) -> dict[str, str]:
        return dict(cast(dict[str, str], self.raw["header_aliases"][kind.contract_key]))

    def conditional_rules(self, kind: Kind) -> dict[str, Any]:
        rules = cast(dict[str, dict[str, Any]], self.raw["conditional_rules"])
        return dict(rules.get(kind.contract_key, {}))


def load_contract() -> Contract:
    data = resources.files("water_alloc.contracts").joinpath("contract.json").read_bytes()
    raw = cast(dict[str, Any], json.loads(data.decode("utf-8")))
    contract = Contract(version=str(raw["contract_version"]), sha256=sha256_bytes(data), raw=raw)
    for kind in Kind:
        if [spec.name for spec in contract.fields(kind)] != contract.headers(kind):
            raise ValueError(f"contract fields for {kind} do not match its header order")
    return contract


CONTRACT = load_contract()
