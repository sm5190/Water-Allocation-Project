# M1 database migration strategy

> **Status (M1a):** M1a is implemented; see [`m1a-storage.md`](m1a-storage.md),
> which governs where this plan differs. The M0-era plan below made four
> statements that are **retracted**:
>
> 1. *A global `import_record_id` primary key.* Wrong: one physical row is read
>    by many batches. `import_record` is keyed by the occurrence
>    `(batch_id, record_id)`.
> 2. *`INSERT … ON CONFLICT DO NOTHING` for idempotence.* Wrong: it silently
>    accepts a different artifact set under the same batch ID. M1a takes a
>    per-batch advisory lock, compares artifact fingerprints, replays exact
>    copies and rejects every variant with a recorded attempt.
> 3. *Data rollback by deleting a batch with cascades.* Wrong: import tables are
>    append-only (triggers and grants) and no foreign key cascades.
> 4. *A CHECK forbidding historical rows from being referenced.* Not possible:
>    CHECK constraints cannot see other tables. M1a uses composite foreign keys
>    that include `kind` (and `disposition`) instead, and CHECKs, not native
>    enums.
>
> Reconciliation storage moves to M1b (computed from database rows, with
> disposition and normalized values compared separately).


M0 writes immutable, deterministic staging artifacts. M1 introduces PostgreSQL
with versioned Alembic migrations and loads those artifacts without changing
their meaning.

## Principles

1. **Staging is the import contract.** M1 loads `staged.jsonl` and
   `quarantine.jsonl` exactly; it never re-parses legacy CSVs differently.
2. **Idempotent load.** Primary keys are the M0 identifiers (`import_batch_id`,
   `import_record_id`). Loading the same batch twice inserts nothing new
   (`INSERT … ON CONFLICT DO NOTHING`) and verifies `artifacts.sha256` first.
3. **Append-only history.** Import rows are never updated or deleted; later
   decisions are separate rows referencing them.
4. **Persistent identity is minted once,** at human acceptance, as a random
   UUID — never derived from content or legacy Rule ID.
5. **Forward-only, reviewed migrations** with a tested downgrade for each
   revision during the pilot; schema changes accompany test evidence.

## Proposed initial tables (revision `0001_import_staging`)

| Table | Key | Columns (from M0 artifacts) |
|---|---|---|
| `import_batch` | `import_batch_id` | tool_version, contract_version, contract_sha256, manifest JSONB, artifacts_sha256, loaded_at |
| `import_file` | (`import_batch_id`, `sheet`) | kind, file_sha256, file_name, size, encoding_declared, encoding_used, bom, line_endings JSONB, file_issues JSONB |
| `import_record` | `import_record_id` | batch, sheet, kind (enum), ordinal, byte_start/end, line_start/end, record_sha256, content_sha256, disposition, raw_cells JSONB, raw_text, fields JSONB, extra JSONB, normalized JSONB, legacy_keys JSONB |
| `import_issue` | (`import_record_id`, seq) | code, severity, field, detail — indexed by (code, severity) and by batch/sheet for review paging |
| `legacy_crosswalk_proposal` | (`import_batch_id`, `import_record_id`) | rule_id_class, proposed_action, sheets_using_rule_id |
| `reconciliation_proposal` | (old batch, new batch, seq) | class, old/new record IDs, changed_fields |

Constraints: `UNIQUE (import_batch_id, sheet, ordinal)`; `kind` is a
PostgreSQL enum; a CHECK forbids `historical_source_log` rows from being
referenced by any current-rule table (enforced again in M1 rule tables via a
foreign key to a kind-filtered view or trigger).

## Acceptance tables (revision `0002_rule_identity`, M1 vertical slice)

* `rule` (`rule_uuid` random, created_at, created_by, reason).
* `rule_legacy_link` (`rule_uuid`, `import_record_id`, link_type
  `initial|revision|alias`, decided_by, decided_at, reason) — the applied
  crosswalk. Unique on `import_record_id` so one import record never maps to
  two rules; many import records may link to one rule only through an explicit
  human decision.
* `workbook_rule_id_alias` (`rule_uuid`, workbook, sheet, workbook_rule_id) —
  unique per (workbook, sheet, workbook_rule_id) so collisions stay visible.

The Arch §09 entities (Instrument, Version, Provision, Rule revision, Evidence
span, Decision, Release) are added in later M1 revisions; legacy rows enter
them only through accepted `rule_legacy_link` decisions.

## Load procedure

1. Verify `artifacts.sha256` and the manifest batch ID.
2. In one transaction: insert batch, files, records, issues, proposals.
3. Record the load in an audit table (actor, time, trace ID).
4. Report counts; they must equal the manifest counts or the transaction
   rolls back.

## Re-import of modified files

A new file version produces a new batch. M1 loads it alongside the old one,
loads the reconciliation proposal, and queues `modified`, `ambiguous`,
`added` and `removed` entries for review. `unchanged` entries may carry the
persistent identity forward only after PM approval of the batch-level
decision. No automatic merge.

## Rollback

* Data: delete one batch's rows by `import_batch_id` (cascading only within
  the import tables, which nothing else references before acceptance).
* Schema: `alembic downgrade -1` per revision, rehearsed in CI on a fixture
  database.
* Code: Git revert through a reviewed pull request; never force-push or
  rewrite shared history.

## Open decisions affecting M1

Target workbook and next Rule ID owner; the Historical Source Log location;
whether self-verification counts as the human decision; hosting of PostgreSQL;
PyMuPDF licensing (for M3).
