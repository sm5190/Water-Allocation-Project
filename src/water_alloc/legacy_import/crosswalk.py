"""Proposed legacy-to-release crosswalk. It is a proposal only and is never applied.

No persistent Rule UUID is minted here; the column is intentionally empty until
M1 acceptance (see docs/m0-import-and-contracts.md, "Identity model").
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from typing import Any

from water_alloc.contracts.model import Kind

COLUMNS = (
    "sheet",
    "ordinal",
    "import_record_id",
    "disposition",
    "workbook_rule_id",
    "provision_id",
    "country",
    "rule_id_class",
    "sheets_using_rule_id",
    "proposed_action",
    "persistent_rule_uuid",
)

_ACTIONS = {
    "unique": "mint persistent rule UUID at M1 acceptance; keep workbook Rule ID as legacy alias",
    "within_sheet_duplicate": "PM review: duplicate Rule ID in sheet; do not merge by Rule ID",
    "cross_sheet_collision": "PM review: Rule ID reused across sheets; do not merge by Rule ID",
    "within_and_cross": "PM review: duplicate in sheet and reused across sheets; do not merge",
    "missing": "PM review: no workbook Rule ID",
    "not_positive_integer": "PM review: workbook Rule ID is not a positive whole number",
}


def build_crosswalk(records: list[dict[str, Any]]) -> list[dict[str, str]]:
    rule_records = [
        r for r in records if r["kind"] == Kind.RULE_REGISTER.value and r["fields"] is not None
    ]
    per_sheet: Counter[tuple[str, str]] = Counter()
    sheets_by_id: dict[str, set[str]] = defaultdict(set)
    for record in rule_records:
        rule_id = (record["fields"].get("Rule ID") or "").strip()
        if rule_id:
            per_sheet[(record["sheet"], rule_id)] += 1
            sheets_by_id[rule_id].add(record["sheet"])

    rows: list[dict[str, str]] = []
    for record in rule_records:
        fields = record["fields"]
        rule_id = (fields.get("Rule ID") or "").strip()
        if not rule_id:
            klass = "missing"
        elif "Rule ID" not in record["normalized"]:
            klass = "not_positive_integer"
        else:
            duplicate = per_sheet[(record["sheet"], rule_id)] > 1
            cross = len(sheets_by_id[rule_id]) > 1
            klass = {
                (False, False): "unique",
                (True, False): "within_sheet_duplicate",
                (False, True): "cross_sheet_collision",
                (True, True): "within_and_cross",
            }[(duplicate, cross)]
        action = _ACTIONS[klass]
        if record["disposition"] == "quarantined":
            action = "resolve quarantine first; then " + action
        rows.append(
            {
                "sheet": record["sheet"],
                "ordinal": str(record["ordinal"]),
                "import_record_id": record["import_record_id"],
                "disposition": record["disposition"],
                "workbook_rule_id": fields.get("Rule ID") or "",
                "provision_id": fields.get("Provision ID") or "",
                "country": fields.get("Country") or "",
                "rule_id_class": klass,
                "sheets_using_rule_id": ";".join(sorted(sheets_by_id.get(rule_id, set()))),
                "proposed_action": action,
                "persistent_rule_uuid": "",
            }
        )
    return rows


def render_crosswalk(rows: list[dict[str, str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    writer.writerows([row[column] for column in COLUMNS] for row in rows)
    return buffer.getvalue().encode("utf-8")
