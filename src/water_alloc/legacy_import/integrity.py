"""Integrity verification of an import output directory before it is used.

Export and reconciliation read staging only through :func:`verify_staging`.
It checks, before any record is returned:

* every required artifact exists;
* the manifest is a JSON object of the expected schema and structure;
* ``artifacts.sha256`` lists exactly the expected artifacts and every digest
  matches, and the manifest's own artifact digests agree;
* JSONL artifacts end with LF and every LF-delimited line is one JSON object
  (records are split on the byte ``\\n`` only, so U+2028, U+2029, U+0085 and
  other Unicode line separators inside evidence are ordinary characters);
* record counts, dispositions, batch identity, sheets and kinds agree with
  the manifest, and Import Record IDs are unique.

Any failure raises :class:`StagingIntegrityError` and nothing is returned.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

from water_alloc.canonical import sha256_bytes
from water_alloc.contracts.model import Kind

DETERMINISTIC = "deterministic"
OPERATIONAL = "operational"
MANIFEST_SCHEMA = "water_alloc.import_manifest/1"
PROFILE_SCHEMA = "water_alloc.profile/1"
ARTIFACT_NAMES = (
    "manifest.json",
    "staged.jsonl",
    "quarantine.jsonl",
    "profile.json",
    "crosswalk_proposed.csv",
)
CHECKSUM_FILE = "artifacts.sha256"
_DIGEST_LINE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9_.]+)$")
_RECORD_KEYS = ("import_batch_id", "import_record_id", "sheet", "kind", "disposition", "ordinal")


class PipelineError(Exception):
    """Base class for import failures that the CLI reports with exit code 2."""


class StagingIntegrityError(PipelineError):
    """The staging directory is missing, incomplete, modified or inconsistent."""


@dataclass(frozen=True)
class StagingSnapshot:
    batch_id: str
    manifest: dict[str, Any]
    staged: list[dict[str, Any]]
    quarantined: list[dict[str, Any]]
    sheets: dict[str, str]  # sheet -> kind value, for every accepted input


def _fail(staging_dir: Path, message: str) -> StagingIntegrityError:
    return StagingIntegrityError(f"staging integrity check failed for {staging_dir}: {message}")


def parse_jsonl(name: str, data: bytes) -> list[dict[str, Any]]:
    """Parse canonical JSONL: one JSON object per LF-terminated line, nothing else."""
    if not data:
        return []
    if not data.endswith(b"\n"):
        raise ValueError(f"{name} is truncated (last record has no terminating LF)")
    records: list[dict[str, Any]] = []
    for number, line in enumerate(data[:-1].split(b"\n"), start=1):
        if not line:
            raise ValueError(f"{name} line {number} is empty")
        try:
            value = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"{name} line {number} is not valid UTF-8 JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{name} line {number} is not a JSON object")
        records.append(cast(dict[str, Any], value))
    return records


def _json_object(name: str, data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"{name} is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{name} is not a JSON object")
    return cast(dict[str, Any], value)


def _check_checksums(raw: dict[str, bytes]) -> None:
    try:
        text = raw[CHECKSUM_FILE].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{CHECKSUM_FILE} is not UTF-8") from exc
    if not text.endswith("\n"):
        raise ValueError(f"{CHECKSUM_FILE} is truncated")
    listed: list[str] = []
    for line in text[:-1].split("\n"):
        match = _DIGEST_LINE.match(line)
        if match is None:
            raise ValueError(f"{CHECKSUM_FILE} has a malformed line: {line!r}")
        digest, name = match[1], match[2]
        listed.append(name)
        if name in raw and sha256_bytes(raw[name]) != digest:
            raise ValueError(f"{name} does not match its checksum (modified or corrupted)")
    if listed != list(ARTIFACT_NAMES):
        raise ValueError(f"{CHECKSUM_FILE} lists {listed}, expected {list(ARTIFACT_NAMES)}")


def _check_manifest(manifest: dict[str, Any], raw: dict[str, bytes]) -> dict[str, str]:
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise ValueError(
            f"manifest schema is {manifest.get('schema')!r}, expected {MANIFEST_SCHEMA}"
        )
    batch = manifest.get("import_batch_id")
    try:
        uuid.UUID(str(batch))
    except ValueError as exc:
        raise ValueError(f"manifest import_batch_id {batch!r} is not a UUID") from exc
    inputs = manifest.get("inputs")
    if not isinstance(inputs, list):
        raise ValueError("manifest inputs must be a list")
    sheets: dict[str, str] = {}
    kinds = {kind.value for kind in Kind}
    for item in cast(list[Any], inputs):
        if not isinstance(item, dict):
            raise ValueError("manifest input entries must be objects")
        entry = cast(dict[str, Any], item)
        sheet, kind = entry.get("sheet"), entry.get("kind")
        if (
            not isinstance(sheet, str)
            or kind not in kinds
            or not isinstance(entry.get("sha256"), str)
        ):
            raise ValueError(f"manifest input entry is incomplete: {entry!r}")
        if sheet in sheets:
            raise ValueError(f"manifest lists sheet {sheet!r} twice")
        sheets[sheet] = cast(str, kind)
    counts = manifest.get("counts")
    if not isinstance(counts, dict):
        raise ValueError("manifest counts must be an object")
    for key in ("staged", "quarantined"):
        value = cast(dict[str, Any], counts).get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"manifest counts.{key} must be a non-negative integer")
    expected = {name: sha256_bytes(raw[name]) for name in ARTIFACT_NAMES if name != "manifest.json"}
    if manifest.get("artifacts") != expected:
        raise ValueError("manifest artifact digests do not match the artifacts")
    return sheets


def _check_records(
    manifest: dict[str, Any],
    sheets: dict[str, str],
    staged: list[dict[str, Any]],
    quarantined: list[dict[str, Any]],
) -> None:
    counts = cast(dict[str, int], manifest["counts"])
    if len(staged) != counts["staged"]:
        raise ValueError(
            f"staged.jsonl has {len(staged)} records, manifest says {counts['staged']}"
        )
    if len(quarantined) != counts["quarantined"]:
        expected = counts["quarantined"]
        raise ValueError(
            f"quarantine.jsonl has {len(quarantined)} records, manifest says {expected}"
        )
    seen: set[str] = set()
    for name, records, disposition in (
        ("staged.jsonl", staged, "staged"),
        ("quarantine.jsonl", quarantined, "quarantined"),
    ):
        for number, record in enumerate(records, start=1):
            where = f"{name} record {number}"
            missing = [key for key in _RECORD_KEYS if key not in record]
            if missing:
                raise ValueError(f"{where} lacks {missing}")
            if record["import_batch_id"] != manifest["import_batch_id"]:
                raise ValueError(f"{where} belongs to batch {record['import_batch_id']!r}")
            if record["disposition"] != disposition:
                raise ValueError(f"{where} has disposition {record['disposition']!r}")
            sheet = record["sheet"]
            if sheet not in sheets:
                raise ValueError(f"{where} names sheet {sheet!r}, which is not in the manifest")
            if record["kind"] != sheets[sheet]:
                raise ValueError(f"{where} has kind {record['kind']!r}; sheet is {sheets[sheet]}")
            record_id = record["import_record_id"]
            if record_id in seen:
                raise ValueError(f"{where} repeats import_record_id {record_id}")
            seen.add(record_id)


@dataclass(frozen=True)
class VerifiedStaging:
    """Everything verify_staging checked, kept from one bounded read per artifact.

    ``artifacts`` holds the exact verified bytes (including ``artifacts.sha256``);
    later stages must use these bytes and never reopen the staging directory.
    The parsed structures are derived from the same bytes and must be treated
    as read-only.
    """

    batch_id: str
    manifest: dict[str, Any]
    profile: dict[str, Any]
    staged: tuple[dict[str, Any], ...]
    quarantined: tuple[dict[str, Any], ...]
    sheets: dict[str, str]
    artifacts: Mapping[str, bytes]

    @property
    def fingerprint(self) -> str:
        """SHA-256 of ``artifacts.sha256``, which covers every artifact digest."""
        return sha256_bytes(self.artifacts[CHECKSUM_FILE])


DEFAULT_MAX_ARTIFACT_BYTES = 1 << 30


def _read_bounded(path: Path, limit: int) -> bytes:
    """Read the whole file once, failing as soon as it exceeds ``limit`` bytes.

    Reads in chunks: ``read(limit + 1)`` would preallocate the full limit.
    """
    chunks: list[bytes] = []
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            total += len(chunk)
            if total > limit:
                raise ValueError(f"{path.name} exceeds the {limit}-byte artifact limit")
            chunks.append(chunk)
    return b"".join(chunks)


def verify_staging(staging_dir: Path) -> StagingSnapshot:
    """Verify an import output directory and return its records, or raise."""
    full = verify_staging_full(staging_dir)
    return StagingSnapshot(
        full.batch_id, full.manifest, list(full.staged), list(full.quarantined), full.sheets
    )


def verify_staging_full(
    staging_dir: Path, max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES
) -> VerifiedStaging:
    """verify_staging, also returning the verified bytes and the parsed profile."""
    det_dir = staging_dir / DETERMINISTIC
    if not det_dir.is_dir():
        raise _fail(staging_dir, f"no {DETERMINISTIC}/ directory (not an import output)")
    raw: dict[str, bytes] = {}
    missing: list[str] = []
    for name in (*ARTIFACT_NAMES, CHECKSUM_FILE):
        path = det_dir / name
        if path.is_file():
            try:
                raw[name] = _read_bounded(path, max_artifact_bytes)
            except ValueError as exc:
                raise _fail(staging_dir, str(exc)) from exc
        else:
            missing.append(name)
    if missing:
        raise _fail(staging_dir, f"missing artifacts {missing}")
    try:
        _check_checksums(raw)
        manifest = _json_object("manifest.json", raw["manifest.json"])
        sheets = _check_manifest(manifest, raw)
        profile = _json_object("profile.json", raw["profile.json"])
        if profile.get("schema") != PROFILE_SCHEMA:
            raise ValueError(f"profile schema is {profile.get('schema')!r}")
        if profile.get("import_batch_id") != manifest["import_batch_id"]:
            raise ValueError("profile belongs to a different batch")
        staged = parse_jsonl("staged.jsonl", raw["staged.jsonl"])
        quarantined = parse_jsonl("quarantine.jsonl", raw["quarantine.jsonl"])
        _check_records(manifest, sheets, staged, quarantined)
    except ValueError as exc:
        raise _fail(staging_dir, str(exc)) from exc
    return VerifiedStaging(
        batch_id=str(manifest["import_batch_id"]),
        manifest=manifest,
        profile=profile,
        staged=tuple(staged),
        quarantined=tuple(quarantined),
        sheets=sheets,
        artifacts=MappingProxyType(dict(raw)),
    )
