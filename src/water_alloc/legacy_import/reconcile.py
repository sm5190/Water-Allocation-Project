"""Propose how records of a modified re-import relate to an earlier import.

The result is a review proposal. It never merges, deletes or re-identifies
records, and it never creates a second logical rule automatically.

Matching, within the same kind and sheet:

1. ``unchanged`` - identical content digest (record may have moved position).
2. ``modified``  - same legacy key (Rule ID + Provision ID + Country for the
   Rule Register) that is unique on both sides; changed fields are listed.
3. ``ambiguous`` - the legacy key is not unique on one side.
4. ``added`` / ``removed`` - no counterpart.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

ACTIONS = {
    "unchanged": "carry forward the existing persistent identity at M1",
    "modified": "review as a candidate new revision of the same logical record; never auto-merge",
    "ambiguous": "PM review: legacy key is not unique; no automatic match",
    "added": "review as a new candidate record",
    "removed": "review: absent from the new file; never auto-delete",
}


def _key(record: dict[str, Any]) -> tuple[str, ...] | None:
    keys = record.get("legacy_keys")
    if not keys:
        return None
    values = tuple((keys[name] or "").strip() for name in sorted(keys))
    return None if not any(values) else values


def _entry(klass: str, old: dict[str, Any] | None, new: dict[str, Any] | None) -> dict[str, Any]:
    some = new if new is not None else old
    assert some is not None
    changed: list[str] = []
    if klass == "modified" and old is not None and new is not None:
        names = sorted(set(old["fields"]) | set(new["fields"]))
        changed = [n for n in names if old["fields"].get(n) != new["fields"].get(n)]
        if old["extra"] != new["extra"]:
            changed.append("(extra columns)")
    return {
        "class": klass,
        "kind": some["kind"],
        "sheet": some["sheet"],
        "old_import_record_id": None if old is None else old["import_record_id"],
        "new_import_record_id": None if new is None else new["import_record_id"],
        "old_ordinal": None if old is None else old["ordinal"],
        "new_ordinal": None if new is None else new["ordinal"],
        "changed_fields": changed,
        "proposed_action": ACTIONS[klass],
    }


def reconcile(
    old_records: list[dict[str, Any]],
    new_records: list[dict[str, Any]],
    old_batch: str,
    new_batch: str,
) -> dict[str, Any]:
    old = [r for r in old_records if r["fields"] is not None]
    new = [r for r in new_records if r["fields"] is not None]
    entries: list[dict[str, Any]] = []

    by_content: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for record in old:
        by_content[(record["kind"], record["sheet"], record["content_sha256"])].append(record)
    matched_old: set[str] = set()
    remaining_new: list[dict[str, Any]] = []
    for record in new:
        bucket = by_content.get((record["kind"], record["sheet"], record["content_sha256"]))
        if bucket:
            counterpart = bucket.pop(0)
            matched_old.add(counterpart["import_record_id"])
            entries.append(_entry("unchanged", counterpart, record))
        else:
            remaining_new.append(record)
    remaining_old = [r for r in old if r["import_record_id"] not in matched_old]

    def index(records: list[dict[str, Any]]) -> dict[tuple[Any, ...], list[dict[str, Any]]]:
        grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
        for record in records:
            key = _key(record)
            if key is not None:
                grouped[(record["kind"], record["sheet"], *key)].append(record)
        return grouped

    old_index, new_index = index(remaining_old), index(remaining_new)
    used_old: set[str] = set()
    used_new: set[str] = set()
    for key in sorted(set(old_index) & set(new_index)):
        olds, news = old_index[key], new_index[key]
        if len(olds) == 1 and len(news) == 1:
            entries.append(_entry("modified", olds[0], news[0]))
        else:
            for record in olds:
                entries.append(_entry("ambiguous", record, None))
            for record in news:
                entries.append(_entry("ambiguous", None, record))
        used_old.update(r["import_record_id"] for r in olds)
        used_new.update(r["import_record_id"] for r in news)

    for record in remaining_new:
        if record["import_record_id"] not in used_new:
            entries.append(_entry("added", None, record))
    for record in remaining_old:
        if record["import_record_id"] not in used_old:
            entries.append(_entry("removed", record, None))

    entries.sort(
        key=lambda e: (
            e["kind"],
            e["sheet"],
            e["new_ordinal"] if e["new_ordinal"] is not None else -1,
            e["old_ordinal"] if e["old_ordinal"] is not None else -1,
            e["class"],
        )
    )
    summary: dict[str, int] = defaultdict(int)
    for entry in entries:
        summary[entry["class"]] += 1
    return {
        "schema": "water_alloc.reconciliation/1",
        "old_import_batch_id": old_batch,
        "new_import_batch_id": new_batch,
        "applied": False,
        "summary": dict(summary),
        "entries": entries,
    }
