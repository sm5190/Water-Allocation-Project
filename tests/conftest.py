from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from water_alloc.contracts.model import Kind
from water_alloc.legacy_import.pipeline import stage_inputs
from water_alloc.legacy_import.stager import FileResult, InputSpec

REPO = Path(__file__).resolve().parents[1]
KIT = REPO / "water-allocation-context" / "design"


@dataclass
class Staged:
    results: list[FileResult]
    records: list[dict[str, Any]]
    rejected: list[dict[str, str]]

    @property
    def staged(self) -> list[dict[str, Any]]:
        return [r for r in self.records if r["disposition"] == "staged"]

    @property
    def quarantined(self) -> list[dict[str, Any]]:
        return [r for r in self.records if r["disposition"] == "quarantined"]

    def codes(self, record: dict[str, Any]) -> set[str]:
        return {issue["code"] for issue in record["issues"]}

    def file_codes(self, index: int = 0) -> set[str]:
        return {issue.code for issue in self.results[index].file_issues}


class Stager:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.counter = 0

    def write(self, data: bytes, name: str | None = None) -> Path:
        self.counter += 1
        path = self.tmp_path / (name or f"input_{self.counter}.csv")
        path.write_bytes(data)
        return path

    def spec(
        self, kind: Kind, data: bytes, sheet: str = "Sheet", encoding: str = "auto"
    ) -> InputSpec:
        return InputSpec(kind, sheet, self.write(data), encoding)

    def one(
        self,
        kind: Kind,
        data: bytes,
        sheet: str = "Sheet",
        encoding: str = "auto",
        mode: str = "legacy",
    ) -> Staged:
        results, records, rejected = stage_inputs(
            [self.spec(kind, data, sheet, encoding)],
            "strict" if mode == "strict" else "legacy",
        )
        return Staged(results, records, rejected)

    def many(self, specs: list[InputSpec]) -> Staged:
        results, records, rejected = stage_inputs(specs, "legacy")
        return Staged(results, records, rejected)


@pytest.fixture
def stager(tmp_path: Path) -> Stager:
    return Stager(tmp_path)
