"""Machine-readable data profile by sheet, country and issue.

All counts are computed from the inputs. No expected legacy count is encoded
anywhere in the importer.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from water_alloc.contracts.model import Kind
from water_alloc.legacy_import.stager import FileResult

_SCRIPTS = (
    ("Arabic", ((0x0600, 0x06FF), (0x0750, 0x077F), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF))),
    ("Hebrew", ((0x0590, 0x05FF),)),
    ("Han", ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))),
    ("CJK punctuation/full-width", ((0x3000, 0x303F), (0xFF00, 0xFFEF))),
    ("Cyrillic", ((0x0400, 0x04FF),)),
    ("Latin-extended", ((0x00C0, 0x024F),)),
)


def scripts_in(text: str) -> list[str]:
    found: set[str] = set()
    for char in text:
        code = ord(char)
        if code < 0x80:
            continue
        for name, ranges in _SCRIPTS:
            if any(low <= code <= high for low, high in ranges):
                found.add(name)
                break
        else:
            found.add("Other non-ASCII")
    return sorted(found)


def _ranges(ordinals: list[int]) -> list[list[int]]:
    ranges: list[list[int]] = []
    for ordinal in sorted(ordinals):
        if ranges and ordinal == ranges[-1][1] + 1:
            ranges[-1][1] = ordinal
        else:
            ranges.append([ordinal, ordinal])
    return ranges


def _issue_counts(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for record in records:
        for issue in record["issues"]:
            counts[issue["code"]][issue["severity"]] += 1
    return {code: dict(sev) for code, sev in counts.items()}


def _country(record: dict[str, Any]) -> str:
    fields = record["fields"]
    if fields is None:
        return "(unparsed)"
    value = fields.get("Country")
    return value.strip() if value and value.strip() else "(blank)"


def build_profile(
    batch_id: str,
    contract_version: str,
    results: list[FileResult],
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    for result in results:
        mine = [r for r in records if r["sheet"] == result.spec.sheet]
        header = result.header
        files.append(
            {
                "sheet": result.spec.sheet,
                "kind": result.spec.kind.value,
                "file_name": result.spec.path.name,
                "sha256": result.decoded.sha256,
                "size_bytes": result.decoded.size,
                "encoding_declared": result.decoded.encoding_declared,
                "encoding_used": result.decoded.encoding_used,
                "bom": result.decoded.bom,
                "line_endings": result.decoded.line_endings,
                "header": None
                if header is None
                else {
                    "mapped": len(header.positions),
                    "missing": [
                        i["field"]
                        for i in (x.to_json() for x in header.issues)
                        if i["code"] == "header_missing_column"
                    ],
                    "unexpected": [label for _, label in sorted(header.extras.items())],
                    "matches_kind": header.best_kind.value,
                },
                "counts": {
                    "physical_records_including_header": len(result.decoded.records),
                    "empty_padding": len(result.padding_ordinals),
                    "staged": sum(1 for r in mine if r["disposition"] == "staged"),
                    "quarantined": sum(1 for r in mine if r["disposition"] == "quarantined"),
                    "malformed_fragments": sum(1 for r in mine if r["fields"] is None),
                },
                "empty_padding_ordinal_ranges": _ranges(result.padding_ordinals),
                "file_issues": [issue.to_json() for issue in result.file_issues],
            }
        )

    by_sheet: dict[str, Any] = {}
    for sheet in sorted({r.spec.sheet for r in results}):
        mine = [r for r in records if r["sheet"] == sheet]
        parsed = [r for r in mine if r["fields"] is not None]
        entry: dict[str, Any] = {
            "records": len(mine),
            "staged": sum(1 for r in mine if r["disposition"] == "staged"),
            "quarantined": sum(1 for r in mine if r["disposition"] == "quarantined"),
            "countries": len({_country(r) for r in parsed}),
            "issues": _issue_counts(mine),
        }
        if mine and mine[0]["kind"] == Kind.RULE_REGISTER.value:
            entry["distinct_source_file_strings"] = len(
                {(r["fields"].get("Source File") or "").strip() for r in parsed} - {""}
            )
            entry["distinct_rule_id_strings"] = len(
                {(r["fields"].get("Rule ID") or "").strip() for r in parsed} - {""}
            )
            entry["needs_review"] = sum(
                1
                for r in parsed
                if (r["fields"].get("Review Flag") or "").strip() == "Needs Review"
            )
        by_sheet[sheet] = entry

    by_country: dict[str, dict[str, Any]] = {}
    for record in records:
        country = _country(record)
        sheet_entry = by_country.setdefault(country, {}).setdefault(
            record["sheet"], {"records": 0, "staged": 0, "quarantined": 0}
        )
        sheet_entry["records"] += 1
        sheet_entry[record["disposition"]] += 1

    return {
        "schema": "water_alloc.profile/1",
        "import_batch_id": batch_id,
        "contract_version": contract_version,
        "files": files,
        "by_sheet": by_sheet,
        "by_country": by_country,
        "issues": _issue_counts(records),
        "rule_ids": _rule_id_profile(records),
        "provision_groups": _provision_profile(records),
        "evidence_scripts": _script_profile(records),
        "possible_evidence_encoding_loss": _encoding_loss_profile(records),
    }


def _encoding_loss_profile(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Records flagged for human review against the archived source."""
    flagged: list[dict[str, Any]] = []
    for record in records:
        fields = sorted(
            {
                issue["field"]
                for issue in record["issues"]
                if issue["code"] == "possible_evidence_encoding_loss"
            }
        )
        if fields:
            flagged.append(
                {
                    "sheet": record["sheet"],
                    "ordinal": record["ordinal"],
                    "import_record_id": record["import_record_id"],
                    "country": _country(record),
                    "disposition": record["disposition"],
                    "fields": fields,
                }
            )
    by_sheet: Counter[str] = Counter(item["sheet"] for item in flagged)
    return {
        "records": len(flagged),
        "by_sheet": dict(sorted(by_sheet.items())),
        "review_required": flagged,
    }


def issue_counts(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Issue counts by code and severity, as written to profile.json."""
    return _issue_counts(records)


def encoding_loss_profile(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The possible_evidence_encoding_loss section, as written to profile.json."""
    return _encoding_loss_profile(records)


def _rule_id_profile(records: list[dict[str, Any]]) -> dict[str, Any]:
    within: dict[str, dict[str, int]] = defaultdict(dict)
    sheets_by_id: dict[str, set[str]] = defaultdict(set)
    counter: Counter[tuple[str, str]] = Counter()
    for record in records:
        if record["kind"] != Kind.RULE_REGISTER.value or record["fields"] is None:
            continue
        rule_id = (record["fields"].get("Rule ID") or "").strip()
        if rule_id:
            counter[(record["sheet"], rule_id)] += 1
            sheets_by_id[rule_id].add(record["sheet"])
    for (sheet, rule_id), count in counter.items():
        if count > 1:
            within[sheet][rule_id] = count
    cross = {rid: sorted(s) for rid, s in sheets_by_id.items() if len(s) > 1}
    return {
        "distinct_rule_id_strings": len(sheets_by_id),
        "within_sheet_duplicates": dict(within),
        "cross_sheet_collision_count": len(cross),
        "cross_sheet_collisions": cross,
    }


def _provision_profile(records: list[dict[str, Any]]) -> dict[str, Any]:
    sizes: Counter[tuple[str, str]] = Counter()
    for record in records:
        if record["kind"] != Kind.RULE_REGISTER.value or record["fields"] is None:
            continue
        provision = (record["fields"].get("Provision ID") or "").strip()
        if provision:
            sizes[(record["sheet"], provision)] += 1
    ranked = sorted(sizes.items(), key=lambda item: (-item[1], item[0]))
    return {
        "distinct": len(sizes),
        "largest": [
            {"sheet": sheet, "provision_id": pid, "rows": rows}
            for (sheet, pid), rows in ranked[:10]
        ],
    }


def _script_profile(records: list[dict[str, Any]]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for record in records:
        if record["kind"] != Kind.RULE_REGISTER.value or record["fields"] is None:
            continue
        evidence = record["fields"].get("Exact Original-Language Evidence") or ""
        for script in scripts_in(evidence):
            counts[script] += 1
    return dict(counts)
