"""Check a verified M0 snapshot and turn it into the exact rows M1a inserts.

Everything here is pure and offline: it works only from the bytes and parsed
structures in :class:`VerifiedStaging` and never reopens the staging
directory. ``verify_staging`` proves the artifacts are intact and mutually
consistent at the file level; this module proves the content is a genuine M0
batch of the supported contract:

* the batch ID recomputes from the M0 identity inputs (kind, sheet, digest,
  declared encoding, and the date format only when one was supplied) and the
  contract digest;
* every Import Record ID recomputes from (file digest, exact sheet, ordinal);
* every content digest recomputes from ``fields`` and ``extra`` with M0's
  canonical JSON; dispositions follow from issue severities;
* per-sheet totals, padding ranges, ordinal coverage, issue counts and the
  encoding-loss review list match profile.json;
* crosswalk_proposed.csv equals what M0's crosswalk builder produces for the
  same records (missing, extra or repeated rows are rejected);
* every deterministic reading recomputes with M0's own code: for each parsed
  record, the issues, normalized values, legacy keys and disposition are
  derived again from its cells, fields and extra values, the header profile
  and the declared date format (``record_findings`` and ``apply_batch_checks``),
  and must match exactly; fields and extra values must partition the cells.

Internal consistency is not source authenticity. The original CSV bytes are not
part of staging, so what only they could prove is carried as a claim and never
"revalidated": file digests (``source_file_sha256``), per-record byte digests
and locations, the raw cells themselves, header labels beyond the profile, and
the free-text reason of a malformed fragment. A coherent forgery of those
claims passes; anything derived from them by M0 code does not.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from water_alloc.canonical import canonical_json, sha256_bytes, sha256_text
from water_alloc.contracts.model import CONTRACT, Contract, Kind
from water_alloc.contracts.validation import ISSUE_CATEGORY, apply_batch_checks, make_issue
from water_alloc.db.projection import Projection, representable
from water_alloc.db.schema import ARTIFACT_FILES, SEVERITIES
from water_alloc.identity import import_batch_id, import_record_id
from water_alloc.legacy_import.crosswalk import COLUMNS, build_crosswalk, render_crosswalk
from water_alloc.legacy_import.integrity import VerifiedStaging
from water_alloc.legacy_import.profile import encoding_loss_profile, issue_counts
from water_alloc.legacy_import.stager import LEGACY_KEY_FIELDS, RECORD_SCHEMA, record_findings

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ISSUE_KEYS = {"category", "code", "severity", "field", "detail"}


class SnapshotRejectedError(Exception):
    """The snapshot is not a loadable batch. ``code`` is safe to store; the
    message may quote source values and is only shown to the local operator."""

    def __init__(self, outcome: str, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.outcome = outcome
        self.code = code


def _inconsistent(code: str, message: str) -> SnapshotRejectedError:
    return SnapshotRejectedError("rejected_inconsistent", code, message)


def _unsupported(code: str, message: str) -> SnapshotRejectedError:
    return SnapshotRejectedError("rejected_unsupported", code, message)


def _unrepresentable(code: str, message: str) -> SnapshotRejectedError:
    return SnapshotRejectedError("rejected_unrepresentable", code, message)


@dataclass
class LoadPlan:
    batch_id: str
    fingerprint: str
    batch_row: dict[str, Any]
    artifact_rows: list[dict[str, Any]]
    file_rows: list[dict[str, Any]]
    rejected_rows: list[dict[str, Any]]
    record_rows: list[dict[str, Any]]
    issue_rows: list[dict[str, Any]]
    crosswalk_rows: list[dict[str, Any]]
    expected_by_sheet: dict[tuple[str, str], int] = field(
        default_factory=dict[tuple[str, str], int]
    )

    def counts(self) -> dict[str, int]:
        return {
            "files": len(self.file_rows),
            "rejected_inputs": len(self.rejected_rows),
            "records": len(self.record_rows),
            "staged": sum(1 for r in self.record_rows if r["disposition"] == "staged"),
            "quarantined": sum(1 for r in self.record_rows if r["disposition"] == "quarantined"),
            "fragments": sum(1 for r in self.record_rows if r["record_shape"] == "fragment"),
            "issues": len(self.issue_rows),
            "crosswalk": len(self.crosswalk_rows),
            "artifacts": len(self.artifact_rows),
            "empty_padding": int(self.batch_row["empty_padding_count"]),
        }

    def incomplete(self) -> dict[str, int]:
        """Rows whose projection lost a column (exact bytes are still stored)."""
        return {
            "records": sum(1 for r in self.record_rows if not r["projection_complete"]),
            "issues": sum(1 for r in self.issue_rows if not r["projection_complete"]),
            "files": sum(1 for r in self.file_rows if not r["projection_complete"]),
            "crosswalk": sum(1 for r in self.crosswalk_rows if not r["projection_complete"]),
            "manifest": 0 if self.batch_row["manifest_projection_complete"] else 1,
        }


# --- small typed accessors -----------------------------------------------------------------
def _str(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise _inconsistent("malformed_value", f"{what} must be a string")
    return value


def _int(value: Any, what: str, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise _inconsistent("malformed_value", f"{what} must be an integer >= {minimum}")
    return value


def _hex(value: Any, what: str) -> str:
    text = _str(value, what)
    if not _HEX64.match(text):
        raise _inconsistent("malformed_value", f"{what} must be a SHA-256 hex digest")
    return text


def _dict(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _inconsistent("malformed_value", f"{what} must be an object")
    return cast(dict[str, Any], value)


def _list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise _inconsistent("malformed_value", f"{what} must be a list")
    return cast(list[Any], value)


def _key(value: str, what: str) -> str:
    """A required key column: must be representable, or the batch is rejected."""
    if not representable(value):
        raise _unrepresentable(
            "key_unrepresentable", f"{what} contains U+0000 or an unpaired surrogate"
        )
    return value


# --- checks ---------------------------------------------------------------------------------
def _check_manifest(snap: VerifiedStaging, contract: Contract) -> list[dict[str, Any]]:
    m = snap.manifest
    if m.get("contract_sha256") != contract.sha256 or m.get("contract_version") != contract.version:
        raise _unsupported(
            "contract_unsupported",
            f"batch uses contract {m.get('contract_version')!r} "
            f"({str(m.get('contract_sha256'))[:12]}...); this loader supports "
            f"{contract.version} ({contract.sha256[:12]}...)",
        )
    if m.get("mode") != "legacy":
        raise _unsupported("mode_unsupported", f"mode {m.get('mode')!r} is not 'legacy'")
    if (
        m.get("persistent_rule_uuids_minted") is not False
        or m.get("crosswalk_applied") is not False
    ):
        raise _inconsistent(
            "identity_flag_set", "M0 batches never mint rule UUIDs or apply the crosswalk"
        )
    _str(m.get("tool_version"), "manifest tool_version")
    inputs = [_dict(item, "manifest input") for item in _list(m.get("inputs"), "manifest inputs")]
    identity_items: list[dict[str, str]] = []
    for item in inputs:
        _key(_str(item.get("sheet"), "input sheet"), "a sheet name")
        _hex(item.get("sha256"), "input sha256")
        _str(item.get("kind"), "input kind")
        _str(item.get("encoding"), "input encoding")
        _str(item.get("encoding_used"), "input encoding_used")
        _key(_str(item.get("file_name"), "input file_name"), "a file name")
        _int(item.get("size_bytes"), "input size_bytes")
        identity = {key: item[key] for key in ("kind", "sheet", "sha256", "encoding")}
        if "date_format" in item:  # supplied, even if empty, is part of the identity
            identity["date_format"] = _key(_str(item["date_format"], "date_format"), "date format")
        identity_items.append(identity)
    recomputed = import_batch_id(identity_items, contract.sha256)
    if recomputed != snap.batch_id:
        raise _inconsistent(
            "batch_id_mismatch",
            f"manifest batch ID {snap.batch_id} does not recompute from its inputs "
            f"(expected {recomputed})",
        )
    counts = _dict(m.get("counts"), "manifest counts")
    if _int(counts.get("files"), "counts.files") != len(inputs):
        raise _inconsistent("count_mismatch", "manifest counts.files differs from its inputs")
    return inputs


def _check_issue(issue: Any, what: str) -> dict[str, Any]:
    entry = _dict(issue, what)
    if set(entry) != _ISSUE_KEYS:
        raise _inconsistent("issue_malformed", f"{what} has keys {sorted(entry)}")
    code = _str(entry["code"], f"{what} code")
    if code not in ISSUE_CATEGORY:
        raise _unsupported("issue_code_unsupported", f"{what} has unknown code {code!r}")
    if entry["category"] != ISSUE_CATEGORY[code]:
        raise _inconsistent("issue_malformed", f"{what} category does not match its code")
    if entry["severity"] not in SEVERITIES:
        raise _inconsistent("issue_malformed", f"{what} has severity {entry['severity']!r}")
    if entry["field"] is not None:
        _str(entry["field"], f"{what} field")
    _str(entry["detail"], f"{what} detail")
    return entry


def _check_record(
    record: dict[str, Any], digests: dict[str, str], where: str
) -> tuple[str, dict[str, Any]]:
    if record.get("schema") != RECORD_SCHEMA:
        raise _unsupported("record_schema_unsupported", f"{where} schema {record.get('schema')!r}")
    sheet = _key(_str(record["sheet"], f"{where} sheet"), f"{where} sheet")
    ordinal = _int(record["ordinal"], f"{where} ordinal", 1)
    source = _hex(record.get("source_file_sha256"), f"{where} source_file_sha256")
    if source != digests[sheet]:
        raise _inconsistent("source_digest_mismatch", f"{where} names another file version")
    expected_id = import_record_id(source, sheet, ordinal)
    if record["import_record_id"] != expected_id:
        raise _inconsistent(
            "record_id_mismatch", f"{where} Import Record ID does not recompute ({expected_id})"
        )
    _hex(record.get("record_sha256"), f"{where} record_sha256")
    location = _dict(record.get("location"), f"{where} location")
    for name in ("byte_start", "byte_end", "line_start", "line_end"):
        _int(location.get(name), f"{where} location.{name}")
    if record.get("persistent_rule_uuid") is not None:
        raise _inconsistent("identity_flag_set", f"{where} carries a persistent rule UUID")

    issues = [
        _check_issue(issue, f"{where} issue {i}")
        for i, issue in enumerate(_list(record.get("issues"), f"{where} issues"))
    ]
    expected_disposition = (
        "quarantined" if any(i["severity"] == "error" for i in issues) else "staged"
    )
    if record["disposition"] != expected_disposition:
        raise _inconsistent(
            "disposition_mismatch", f"{where} disposition does not follow from its issues"
        )

    if record.get("fields") is None:
        shape = "fragment"
        if (
            record.get("raw_cells") is not None
            or not isinstance(record.get("raw_text"), str)
            or record.get("extra") != {}
            or record.get("normalized") != {}
            or record.get("legacy_keys") is not None
            or record.get("content_sha256") is not None
            or record["disposition"] != "quarantined"
        ):
            raise _inconsistent("record_shape_invalid", f"{where} is not a valid fragment")
    else:
        shape = "parsed"
        fields = _dict(record["fields"], f"{where} fields")
        extra = _dict(record.get("extra"), f"{where} extra")
        _dict(record.get("normalized"), f"{where} normalized")
        _dict(record.get("legacy_keys"), f"{where} legacy_keys")
        cells = _list(record.get("raw_cells"), f"{where} raw_cells")
        if not all(isinstance(c, str) for c in cells) or "raw_text" in record:
            raise _inconsistent("record_shape_invalid", f"{where} is not a valid parsed record")
        recomputed = sha256_text(canonical_json({"fields": fields, "extra": extra}))
        if record.get("content_sha256") != recomputed:
            raise _inconsistent(
                "content_hash_mismatch", f"{where} content digest does not recompute"
            )
    return shape, {"issues": issues}


def _expand_ranges(ranges: list[Any], what: str) -> list[int]:
    ordinals: list[int] = []
    previous_end: int | None = None
    for item in ranges:
        pair = _list(item, what)
        if len(pair) != 2:
            raise _inconsistent("padding_mismatch", f"{what} entries must be [start, end]")
        start, end = _int(pair[0], what, 1), _int(pair[1], what, 1)
        if end < start or (previous_end is not None and start <= previous_end + 1):
            raise _inconsistent("padding_mismatch", f"{what} ranges are not maximal and sorted")
        ordinals.extend(range(start, end + 1))
        previous_end = end
    return ordinals


def _artifact_lines(data: bytes) -> list[bytes]:
    return data[:-1].split(b"\n") if data else []


def _parse_crosswalk(data: bytes) -> list[dict[str, str]]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _inconsistent("crosswalk_mismatch", "crosswalk is not UTF-8") from exc
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows or rows[0] != list(COLUMNS):
        raise _inconsistent("crosswalk_mismatch", "crosswalk header differs from M0's columns")
    parsed: list[dict[str, str]] = []
    for number, row in enumerate(rows[1:], start=2):
        if len(row) != len(COLUMNS):
            raise _inconsistent(
                "crosswalk_mismatch", f"crosswalk row {number} has {len(row)} cells"
            )
        parsed.append(dict(zip(COLUMNS, row, strict=True)))
    return parsed


def _check_crosswalk(data: bytes, records: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    parsed = _parse_crosswalk(data)
    expected = build_crosswalk(list(records))
    if parsed != expected:
        ids = Counter(row["import_record_id"] for row in parsed)
        want = {row["import_record_id"] for row in expected}
        repeated = sorted(i for i, n in ids.items() if n > 1)
        missing = sorted(want - set(ids))
        extra = sorted(set(ids) - want)
        changed = sum(1 for row in parsed if row not in expected)
        raise _inconsistent(
            "crosswalk_mismatch",
            f"crosswalk differs from M0 generation: {len(missing)} missing, {len(extra)} extra, "
            f"{len(repeated)} repeated, {changed} rows not as generated",
        )
    if render_crosswalk(expected) != data:
        raise _inconsistent("crosswalk_mismatch", "crosswalk bytes are not M0's rendering")
    return parsed


def _check_profile(
    snap: VerifiedStaging,
    inputs: list[dict[str, Any]],
    records: Sequence[dict[str, Any]],
    contract: Contract,
) -> list[dict[str, Any]]:
    p = snap.profile
    if p.get("contract_version") != contract.version:
        raise _inconsistent("profile_mismatch", "profile contract version differs")
    files = [_dict(f, "profile file") for f in _list(p.get("files"), "profile files")]
    if [f.get("sheet") for f in files] != [i["sheet"] for i in inputs]:
        raise _inconsistent("profile_mismatch", "profile files do not match manifest inputs")
    for entry, item in zip(files, inputs, strict=True):
        pairs = (
            ("kind", "kind"),
            ("sha256", "sha256"),
            ("size_bytes", "size_bytes"),
            ("encoding_declared", "encoding"),
            ("encoding_used", "encoding_used"),
            ("file_name", "file_name"),
        )
        for profile_key, manifest_key in pairs:
            if entry.get(profile_key) != item[manifest_key]:
                raise _inconsistent(
                    "profile_mismatch", f"profile file {profile_key} differs from the manifest"
                )
    by_sheet = _dict(p.get("by_sheet"), "profile by_sheet")
    if set(by_sheet) != {i["sheet"] for i in inputs}:
        raise _inconsistent("profile_mismatch", "profile by_sheet does not list every sheet")
    total_padding = 0
    for entry in files:
        sheet = entry["sheet"]
        mine = [r for r in records if r["sheet"] == sheet]
        counts = _dict(entry.get("counts"), "profile file counts")
        actual = {
            "staged": sum(1 for r in mine if r["disposition"] == "staged"),
            "quarantined": sum(1 for r in mine if r["disposition"] == "quarantined"),
            "malformed_fragments": sum(1 for r in mine if r["fields"] is None),
        }
        for key, value in actual.items():
            if counts.get(key) != value:
                raise _inconsistent("count_mismatch", f"profile file counts.{key} differs")
        padding = _expand_ranges(
            _list(entry.get("empty_padding_ordinal_ranges"), "padding ranges"), "padding ranges"
        )
        if _int(counts.get("empty_padding"), "counts.empty_padding") != len(padding):
            raise _inconsistent("padding_mismatch", "padding count differs from its ranges")
        physical = _int(counts.get("physical_records_including_header"), "counts.physical_records")
        ordinals = [r["ordinal"] for r in mine]
        covered = sorted(ordinals + padding)
        if covered != list(range(1, physical)):
            raise _inconsistent(
                "ordinal_coverage_mismatch",
                "record and padding ordinals do not cover every physical record exactly once",
            )
        total_padding += len(padding)
        sheet_entry = _dict(by_sheet[sheet], "profile by_sheet entry")
        expected_sheet = {
            "records": len(mine),
            "staged": actual["staged"],
            "quarantined": actual["quarantined"],
            "issues": issue_counts(mine),
        }
        for key, value in expected_sheet.items():
            if sheet_entry.get(key) != value:
                raise _inconsistent("count_mismatch", f"profile by_sheet {key} differs")
        for i, issue in enumerate(_list(entry.get("file_issues"), "file issues")):
            _check_issue(issue, f"file issue {i}")
    manifest_counts = cast(dict[str, Any], snap.manifest["counts"])
    if manifest_counts.get("empty_padding") != total_padding:
        raise _inconsistent("padding_mismatch", "manifest padding total differs from the profile")
    if p.get("issues") != issue_counts(list(records)):
        raise _inconsistent("issue_profile_mismatch", "profile issue counts differ")
    if p.get("possible_evidence_encoding_loss") != encoding_loss_profile(list(records)):
        raise _inconsistent(
            "encoding_loss_mismatch", "profile encoding-loss review list differs from the records"
        )
    return files


# --- deterministic readings ---------------------------------------------------------------
_OVERFLOW = re.compile(r"^__overflow_([1-9][0-9]*)$")


def _header_shape(
    entry: dict[str, Any], kind: Kind, contract: Contract
) -> tuple[int, list[str], list[str], bool] | None:
    """(width, missing fields, unexpected labels in column order, kind mismatch) or None."""
    header = entry.get("header")
    codes = {i["code"] for i in cast(list[dict[str, Any]], entry["file_issues"])}
    if header is None:
        if "no_header" not in codes:
            raise _inconsistent("header_profile_inconsistent", "headerless file lacks no_header")
        return None
    header = _dict(header, "profile header")
    mapped = _int(header.get("mapped"), "header mapped")
    missing = [_str(m, "missing header") for m in _list(header.get("missing"), "header missing")]
    unexpected = [
        _str(u, "unexpected header") for u in _list(header.get("unexpected"), "header unexpected")
    ]
    headers = list(contract.headers(kind))
    if (
        len(set(missing)) != len(missing)
        or not set(missing) <= set(headers)
        or mapped + len(missing) != len(headers)
    ):
        raise _inconsistent("header_profile_inconsistent", "header mapped/missing do not add up")
    try:
        matches = Kind(_str(header.get("matches_kind"), "header matches_kind"))
    except ValueError as exc:
        raise _inconsistent("header_profile_inconsistent", "unknown header kind") from exc
    mismatch = matches is not kind
    if mismatch != ("kind_header_mismatch" in codes):
        raise _inconsistent(
            "header_profile_inconsistent", "kind_header_mismatch does not follow from the header"
        )
    return mapped + len(unexpected), missing, unexpected, mismatch


def _ordered_extra(
    extra: dict[str, Any], cells: list[str], width: int, unexpected: list[str], where: str
) -> dict[str, str]:
    """Extra values in M0's column order; rejects keys that cannot have come from M0."""
    labels = list(dict.fromkeys(unexpected))
    overflow_expected = {f"__overflow_{p + 1}" for p in range(width, len(cells))}
    named = [k for k in extra if not _OVERFLOW.match(k) or k in labels]
    overflow = [k for k in extra if k not in named]
    if (
        not all(isinstance(v, str) for v in extra.values())
        or not set(named) <= set(labels)
        or set(overflow) != overflow_expected
        or (len(cells) >= width and set(named) != set(labels))
    ):
        raise _inconsistent(
            "field_mapping_inconsistent", f"{where} extra keys do not fit its header"
        )
    ordered = {label: cast(str, extra[label]) for label in labels if label in extra}
    for key in sorted(overflow, key=lambda k: int(k.rsplit("_", 1)[1])):
        ordered[key] = cast(str, extra[key])
    return ordered


def _check_readings(
    inputs: list[dict[str, Any]],
    files: list[dict[str, Any]],
    records: Sequence[dict[str, Any]],
    contract: Contract,
) -> None:
    """Recompute every deterministic reading with M0's own code and compare exactly."""
    sheets: dict[str, tuple[Kind, str | None, tuple[int, list[str], list[str], bool] | None]] = {}
    for item, entry in zip(inputs, files, strict=True):
        try:
            kind = Kind(item["kind"])
        except ValueError as exc:
            raise _unsupported("kind_unsupported", f"unknown kind {item['kind']!r}") from exc
        sheets[item["sheet"]] = (
            kind,
            item.get("date_format"),
            _header_shape(entry, kind, contract),
        )

    candidates: list[dict[str, Any]] = []
    normalized: list[dict[str, Any]] = []
    for number, record in enumerate(records, start=1):
        where = f"record {number} ({record['import_record_id']})"
        kind, date_format, shape = sheets[record["sheet"]]
        if record["kind"] != kind.value:
            raise _inconsistent("kind_mismatch", f"{where} kind differs from its file")
        if record["fields"] is None:
            issues = cast(list[dict[str, Any]], record["issues"])
            detail = issues[0]["detail"] if len(issues) == 1 else None
            if (
                not isinstance(detail, str)
                or issues[0] != make_issue("csv_parse_error", "legacy", None, detail).to_json()
                or (shape is None and detail != "file has no header")
            ):
                raise _inconsistent("issue_mismatch", f"{where} fragment issues are not M0's")
            candidates.append({**record, "issues": list(issues)})
            normalized.append({})
            continue
        if shape is None:
            raise _inconsistent("record_shape_invalid", f"{where} is parsed in a headerless file")
        width, missing, unexpected, mismatch = shape
        cells = cast(list[str], record["raw_cells"])
        fields = cast(dict[str, Any], record["fields"])
        extra = cast(dict[str, Any], record["extra"])
        headers = list(contract.headers(kind))
        present = [v for v in fields.values() if v is not None]
        if (
            set(fields) != set(headers)
            or not all(v is None or isinstance(v, str) for v in fields.values())
            or any(fields[name] is not None for name in missing)
            or (len(cells) >= width and len(present) != len(headers) - len(missing))
        ):
            raise _inconsistent(
                "field_mapping_inconsistent", f"{where} fields do not fit its header"
            )
        ordered = _ordered_extra(extra, cells, width, unexpected, where)
        fields = {name: fields[name] for name in headers}
        if len(set(unexpected)) == len(unexpected) and Counter(cells) != Counter(
            [*present, *ordered.values()]
        ):
            raise _inconsistent(
                "field_mapping_inconsistent", f"{where} fields and extra do not partition its cells"
            )
        try:
            issues, values = record_findings(
                kind, cells, width, fields, ordered, "legacy", mismatch, contract, date_format
            )
        except ValueError as exc:
            raise _unsupported("date_format_unsupported", f"{where}: {exc}") from exc
        legacy = {name: fields.get(name) for name in LEGACY_KEY_FIELDS[kind]}
        if record["legacy_keys"] != legacy:
            raise _inconsistent("legacy_keys_mismatch", f"{where} legacy keys do not recompute")
        candidates.append({**record, "issues": [i.to_json() for i in issues]})
        normalized.append(values)

    apply_batch_checks(candidates, "legacy")
    for record, candidate, values in zip(records, candidates, normalized, strict=True):
        where = f"record {record['import_record_id']}"
        if record["normalized"] != values:
            raise _inconsistent(
                "normalized_mismatch", f"{where} normalized values do not recompute"
            )
        if record["issues"] != candidate["issues"]:
            raise _inconsistent("issue_mismatch", f"{where} issues do not recompute")
        if record["disposition"] != candidate["disposition"]:
            raise _inconsistent("disposition_mismatch", f"{where} disposition does not recompute")


# --- plan -----------------------------------------------------------------------------------
def build_load_plan(snap: VerifiedStaging, contract: Contract = CONTRACT) -> LoadPlan:
    """Check the snapshot and build every row to insert, or raise SnapshotRejectedError."""
    inputs = _check_manifest(snap, contract)
    digests = {i["sheet"]: i["sha256"] for i in inputs}
    sort_key = {i["sheet"]: (i["kind"], i["sheet"]) for i in inputs}

    checked: list[tuple[dict[str, Any], str, str, int, bytes]] = []
    for name, records in (("staged.jsonl", snap.staged), ("quarantine.jsonl", snap.quarantined)):
        lines = _artifact_lines(snap.artifacts[name])
        previous: tuple[str, str, int] | None = None
        for number, (record, line) in enumerate(zip(records, lines, strict=True), start=1):
            where = f"{name} record {number}"
            shape, _ = _check_record(record, digests, where)
            position = (*sort_key[record["sheet"]], record["ordinal"])
            if previous is not None and position <= previous:
                raise _inconsistent("record_order_invalid", f"{where} is out of M0 order")
            previous = position
            checked.append((record, shape, name, number, line))
    ordered = sorted(checked, key=lambda c: (*sort_key[c[0]["sheet"]], c[0]["ordinal"]))
    all_records = [c[0] for c in ordered]

    files = _check_profile(snap, inputs, all_records, contract)
    crosswalk = _check_crosswalk(snap.artifacts["crosswalk_proposed.csv"], all_records)
    _check_readings(inputs, files, all_records, contract)

    rejected_entries = [
        _dict(e, "rejected input") for e in _list(snap.manifest.get("rejected_inputs"), "rejected")
    ]
    batch = snap.batch_id
    manifest_projection = Projection()
    manifest_value = manifest_projection.column("manifest", snap.manifest)
    counts = cast(dict[str, Any], snap.manifest["counts"])
    batch_row: dict[str, Any] = {
        "batch_id": batch,
        "artifact_fingerprint": snap.fingerprint,
        "manifest_sha256": sha256_bytes(snap.artifacts["manifest.json"]),
        "contract_version": contract.version,
        "contract_sha256": contract.sha256,
        "tool_version": snap.manifest["tool_version"],
        "mode": "legacy",
        "files_count": len(inputs),
        "staged_count": counts["staged"],
        "quarantined_count": counts["quarantined"],
        "empty_padding_count": counts["empty_padding"],
        "manifest": manifest_value,
        "manifest_projection_complete": manifest_projection.complete,
        "load_outcome": "inserted",
    }
    artifact_rows = [
        {
            "batch_id": batch,
            "name": name,
            "sha256": sha256_bytes(snap.artifacts[name]),
            "size_bytes": len(snap.artifacts[name]),
            "content": snap.artifacts[name],
        }
        for name in ARTIFACT_FILES
    ]

    file_rows: list[dict[str, Any]] = []
    for item, entry in zip(inputs, files, strict=True):
        sheet = item["sheet"]
        projection = Projection()
        header = entry.get("header")
        file_counts = cast(dict[str, Any], entry["counts"])
        file_rows.append(
            {
                "batch_id": batch,
                "sheet": sheet,
                "kind": item["kind"],
                "file_sha256": item["sha256"],
                "file_name": item["file_name"],
                "size_bytes": item["size_bytes"],
                "encoding_declared": item["encoding"],
                "encoding_used": item["encoding_used"],
                "date_format": item.get("date_format"),
                "bom": bool(entry.get("bom")),
                "line_endings": projection.column("line_endings", entry.get("line_endings")),
                "has_header": header is not None,
                "header_profile": None
                if header is None
                else projection.column("header_profile", header),
                "file_issues": projection.column("file_issues", entry.get("file_issues")),
                "padding_ordinal_ranges": entry["empty_padding_ordinal_ranges"],
                "physical_records": file_counts["physical_records_including_header"],
                "staged_count": file_counts["staged"],
                "quarantined_count": file_counts["quarantined"],
                "fragment_count": file_counts["malformed_fragments"],
                "padding_count": file_counts["empty_padding"],
                **projection.flags(),
            }
        )

    input_sheets = set(digests)
    rejected_rows: list[dict[str, Any]] = []
    for entry in rejected_entries:
        sheet = _key(_str(entry.get("sheet"), "rejected sheet"), "a rejected sheet name")
        if sheet in input_sheets:
            raise _inconsistent("rejected_input_invalid", "a rejected sheet is also an input")
        if not representable(entry):
            raise _unrepresentable("key_unrepresentable", "a rejected input is unrepresentable")
        rejected_rows.append(
            {
                "batch_id": batch,
                "sheet": sheet,
                "sha256": _hex(entry.get("sha256"), "rejected sha256"),
                "reason": _str(entry.get("reason"), "rejected reason"),
                "entry": entry,
            }
        )

    record_rows: list[dict[str, Any]] = []
    issue_rows: list[dict[str, Any]] = []
    expected_by_sheet: Counter[tuple[str, str]] = Counter()
    for record, shape, artifact, line_number, line in ordered:
        projection = Projection()
        location = cast(dict[str, int], record["location"])
        parsed = shape == "parsed"
        record_rows.append(
            {
                "batch_id": batch,
                "record_id": record["import_record_id"],
                "sheet": record["sheet"],
                "kind": record["kind"],
                "source_file_sha256": record["source_file_sha256"],
                "ordinal": record["ordinal"],
                "record_shape": shape,
                "disposition": record["disposition"],
                "record_sha256": record["record_sha256"],
                "content_sha256": record.get("content_sha256"),
                "byte_start": location["byte_start"],
                "byte_end": location["byte_end"],
                "line_start": location["line_start"],
                "line_end": location["line_end"],
                "artifact_name": artifact,
                "artifact_line": line_number,
                "line_sha256": sha256_bytes(line),
                "raw_cells": projection.column("raw_cells", record["raw_cells"])
                if parsed
                else None,
                "raw_text": None if parsed else projection.column("raw_text", record["raw_text"]),
                "fields": projection.column("fields", record["fields"]) if parsed else None,
                "extra": projection.column("extra", record["extra"]) if parsed else None,
                "normalized": projection.column("normalized", record["normalized"]),
                "legacy_keys": projection.column("legacy_keys", record["legacy_keys"])
                if parsed
                else None,
                **projection.flags(),
            }
        )
        expected_by_sheet[(record["sheet"], record["disposition"])] += 1
        for seq, issue in enumerate(record["issues"]):
            for required in ("code", "severity", "category"):
                _key(issue[required], f"issue {required}")
            issue_projection = Projection()
            issue_rows.append(
                {
                    "batch_id": batch,
                    "record_id": record["import_record_id"],
                    "seq": seq,
                    "code": issue["code"],
                    "severity": issue["severity"],
                    "category": issue["category"],
                    "field": issue_projection.column("field", issue["field"]),
                    "detail": issue_projection.column("detail", issue["detail"]),
                    **issue_projection.flags(),
                }
            )

    crosswalk_rows: list[dict[str, Any]] = []
    for row in crosswalk:
        projection = Projection()
        crosswalk_rows.append(
            {
                "batch_id": batch,
                "record_id": row["import_record_id"],
                "kind": "rule_register",
                "disposition": row["disposition"],
                "rule_id_class": row["rule_id_class"],
                "workbook_rule_id": projection.column("workbook_rule_id", row["workbook_rule_id"]),
                "provision_id": projection.column("provision_id", row["provision_id"]),
                "country": projection.column("country", row["country"]),
                "sheets_using_rule_id": projection.column(
                    "sheets_using_rule_id", row["sheets_using_rule_id"]
                ),
                "proposed_action": _key(row["proposed_action"], "crosswalk action"),
                **projection.flags(),
            }
        )

    return LoadPlan(
        batch_id=batch,
        fingerprint=snap.fingerprint,
        batch_row=batch_row,
        artifact_rows=artifact_rows,
        file_rows=file_rows,
        rejected_rows=rejected_rows,
        record_rows=record_rows,
        issue_rows=issue_rows,
        crosswalk_rows=crosswalk_rows,
        expected_by_sheet=dict(expected_by_sheet),
    )
