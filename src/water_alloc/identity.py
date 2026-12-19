"""Identifier construction.

Five identifiers are kept distinct (see docs/m0-import-and-contracts.md):

* Import Batch ID   - one import invocation over a specific set of input files.
* Import Record ID  - one physical record in one specific file version.
* Persistent Rule UUID - identity of a logical research rule. NOT minted in M0.
* Workbook Rule ID  - the legacy/sequential "Rule ID" cell, kept as a raw string.
* Provision ID      - the "Provision ID" cell, kept as a raw string.

Import identifiers are UUIDv5 values derived from content digests, so they are
reproducible. They must never be reused as persistent research identities,
because editing a file changes its digest and therefore every record ID in it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from water_alloc.canonical import canonical_json

NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "urn:water-allocation-project:legacy-import:v1")


def import_record_id(file_sha256: str, sheet: str, ordinal: int) -> str:
    return str(uuid.uuid5(NAMESPACE, f"record\x1f{file_sha256}\x1f{sheet}\x1f{ordinal}"))


def import_batch_id(inputs: Iterable[dict[str, str]], contract_sha256: str) -> str:
    """Derive the batch ID from the order-independent set of inputs and the contract."""
    keyed = sorted(canonical_json(item) for item in inputs)
    payload = canonical_json({"contract": contract_sha256, "inputs": keyed})
    return str(uuid.uuid5(NAMESPACE, f"batch\x1f{payload}"))
