# M1a: PostgreSQL storage and verified staging loader

M1a stores verified M0 staging snapshots in PostgreSQL, exactly once, without
changing their meaning. It mints no research identity, applies no crosswalk
and performs no reconciliation. Web endpoints, jobs, model APIs, Drive and UI
are out of scope.

## 1. Identity

| Identifier | Source | Unique? |
|---|---|---|
| `batch_id` | M0 Import Batch ID (inputs + contract digest) | Primary key of `import_batch` |
| `record_id` | M0 Import Record ID (file digest, sheet, ordinal) | **Not** unique alone: one physical row appears once per batch that reads it |
| `(batch_id, record_id)` | an **occurrence**: one physical row as read by one batch | Primary key of `import_record` |
| `artifact_fingerprint` | SHA-256 of the exact `artifacts.sha256` bytes (covers all five artifacts) | Replay test |

M0 identifiers and bytes are unchanged (golden vectors in
`tests/db/test_db_plan.py` were produced by the `v0.1.0` tag's code). A future
staging-semantics version is described in §9 and is not implemented.

## 2. Schema (schema `walloc`, Alembic revisions 0001-0004)

```mermaid
erDiagram
    IMPORT_ATTEMPT ||--o| IMPORT_BATCH : "inserting attempt (attempt_id, outcome='inserted', batch)"
    IMPORT_ATTEMPT ||--o{ IMPORT_ATTEMPT_ARTIFACT : "keeps rejected conflict bytes"
    IMPORT_ATTEMPT ||--o{ AUDIT_EVENT : describes
    IMPORT_BATCH ||--|{ IMPORT_ARTIFACT : "exact verified bytes (6 files)"
    IMPORT_BATCH ||--|{ IMPORT_FILE : "one per input sheet"
    IMPORT_BATCH ||--o{ IMPORT_REJECTED_INPUT : "duplicate-input provenance"
    IMPORT_FILE ||--o{ IMPORT_RECORD : "FK (batch, sheet, kind, file_sha256)"
    IMPORT_RECORD ||--o{ IMPORT_ISSUE : "FK (batch, record)"
    IMPORT_RECORD ||--o| CROSSWALK_PROPOSAL : "FK (batch, record, kind, disposition)"

    IMPORT_ATTEMPT {
        uuid attempt_id PK
        text outcome "8 values"
        uuid claimed_batch_id "no FK; unique where outcome=inserted"
        text artifact_fingerprint
        text conflict_class "provenance_only|content|unclassified"
        jsonb conflict_paths "redacted"
        text error_code
        text failure_stage
        jsonb diagnostics "redacted"
        text actor_label "non-blank, self-declared"
        bool actor_authenticated "always false"
        text source_label
        text tool_version
        uuid trace_id
    }
    IMPORT_BATCH {
        uuid batch_id PK
        text artifact_fingerprint
        text manifest_sha256
        text contract_version
        text contract_sha256
        text tool_version
        int staged_count
        int quarantined_count
        int empty_padding_count
        jsonb manifest "projection"
        uuid load_attempt_id "UNIQUE; composite FK"
    }
    IMPORT_ARTIFACT {
        uuid batch_id PK
        text name PK
        text sha256 "CHECK = sha256(content)"
        bigint size_bytes "CHECK = octet_length"
        bytea content
    }
    IMPORT_FILE {
        uuid batch_id PK
        text sheet PK "COLLATE C"
        text kind
        text file_sha256 "UNIQUE (batch, sheet, kind, file_sha256)"
        text date_format "NULL = not supplied"
        jsonb padding_ordinal_ranges
        bool projection_complete
        jsonb unrepresentable_columns
    }
    IMPORT_RECORD {
        uuid batch_id PK
        uuid record_id PK "indexed alone"
        text sheet "UNIQUE (batch, sheet, ordinal)"
        text kind
        int ordinal
        text record_shape "parsed|fragment"
        text disposition "staged|quarantined"
        text content_sha256 "NULL only for fragments"
        text artifact_name
        int artifact_line
        text line_sha256
        jsonb fields "projection"
        bool projection_complete
        jsonb unrepresentable_columns
    }
    IMPORT_ISSUE {
        uuid batch_id PK
        uuid record_id PK
        int seq PK
        text code
        text severity
        text category
    }
    CROSSWALK_PROPOSAL {
        uuid batch_id PK
        uuid record_id PK
        text kind "= rule_register"
        text disposition
        text rule_id_class
        text sheets_using_rule_id "M0 string, as-is"
    }
```

### Constraint list

| Table | Constraint | Guarantees |
|---|---|---|
| all ten tables | `<t>_append_only` (BEFORE UPDATE OR DELETE), `<t>_no_truncate` triggers | History cannot be rewritten, even by the owner (SQLSTATE 23001) |
| all ten tables | `REVOKE ALL FROM PUBLIC`; `GRANT SELECT, INSERT TO walloc_runtime` | The runtime role can only read and append (42501 otherwise) |
| `import_batch`, `import_attempt` | `created_txid` (NOT NULL, `ck_<t>_created_txid > 0`), stamped by the BEFORE INSERT trigger `<t>_stamp_creator` with `pg_current_xact_id()` (a supplied value is overwritten) | Records which transaction created the row (0004) |
| `import_artifact`, `import_file`, `import_rejected_input`, `import_record`, `import_issue`, `crosswalk_proposal` | BEFORE INSERT trigger `<t>_sealed` → `walloc.require_open_batch()` | **Sealing:** a child row may only be inserted by the transaction that created its batch. Batch not visible: 23503; batch created by another transaction (committed): 23001 "is sealed". Applies to the owner too (0004) |
| `import_attempt_artifact` | BEFORE INSERT trigger `import_attempt_artifact_sealed` → `walloc.require_open_conflict_attempt()` | Conflict evidence only for a `rejected_conflict` attempt (23514 otherwise), and only in the transaction that created it (23001 afterwards) (0004) |
| `import_attempt` | `ck_import_attempt_outcome`, `_conflict_class`, `_conflict_only_on_conflict`, `_error_code`, `_batch_known`, `_fingerprint`, `_actor`, `_actor_self_declared` | Receipts are internally consistent; actors are non-blank and never "authenticated" |
| `import_attempt` | `uq_import_attempt_one_insert_per_batch` (partial unique) | At most one inserting attempt per batch |
| `import_batch` | `fk_import_batch_inserting_attempt` (attempt_id, outcome, batch) + `ck_import_batch_load_outcome` | A batch exists only through its own `inserted` attempt |
| `import_batch` | digest formats, `mode = 'legacy'`, non-negative counts, manifest projection flag | |
| `import_artifact`, `import_attempt_artifact` | `sha256 = encode(sha256(content),'hex')`, `size_bytes = octet_length(content)`, name in the six artifact names | Stored bytes match their digests, checked by the database |
| `import_file` | `uq_import_file_sheet_kind_digest`; kind CHECK; projection checks | Target of the record FK |
| `import_record` | PK `(batch_id, record_id)`; `uq_import_record_sheet_ordinal`; `uq_import_record_kind_disposition` | One occurrence per batch row |
| `import_record` | `fk_import_record_file (batch, sheet, kind, source_file_sha256)` | A record's kind and file digest cannot disagree with its file |
| `import_record` | `ck_import_record_fragment`, `_fragment_text`, `_parsed`, `_parsed_complete`, `_projection_flag`, `_artifact`, `_digests`, `_locations`, `_ordinal` | Shape invariants below |
| `import_issue` | FK `(batch_id, record_id)`; severity and category CHECKs | |
| `crosswalk_proposal` | FK `(batch, record, kind, disposition)` to `import_record`; `kind = 'rule_register'` | Proposals only for Rule Register occurrences, with the record's actual disposition |
| every FK | `ON DELETE NO ACTION` | Nothing cascades |

### Record shapes (`record_shape` is explicit; never inferred from NULLs)

| Shape | Projection complete | Invariant |
|---|---|---|
| parsed | yes | `raw_cells`, `fields`, `extra`, `normalized`, `legacy_keys` present; `content_sha256` present; `raw_text` NULL |
| parsed | no | IDs, hashes, disposition, `artifact_name`/`artifact_line`/`line_sha256` kept; affected columns SQL NULL and listed in `unrepresentable_columns` |
| fragment | either | always `quarantined`; `fields`, `raw_cells`, `extra`, `content_sha256` NULL; `raw_text` present when representable |

SQL NULL in a projection column means "absent for this shape" or "listed in
`unrepresentable_columns`". JSON `null` values inside a JSONB object (for
example a missing cell inside `fields`) are preserved as JSON nulls.

## 3. What PostgreSQL cannot represent

`text` and `jsonb` cannot hold U+0000, and neither can hold an unpaired
surrogate. Detection runs on the **decoded** value
(`water_alloc.db.projection.representable`): a real U+0000 is unrepresentable,
while the literal six characters `\u0000` are ordinary text.

* Projection columns (fields, raw cells, fragment text, issue field and detail,
  crosswalk cells, header profile, file issues) become SQL NULL, the row
  records the column name, and `projection_complete` is false.
* Nothing is stripped or replaced. The exact bytes remain in `import_artifact`.
* Required keys (sheet, file name, issue code, severity, category,
  rejected-input entries, crosswalk action) cannot be nulled: such a batch is
  rejected as `rejected_unrepresentable` before any row is written.
* `walloc db show` reports incomplete projections per sheet, so review can see
  them. Projection gaps are not evidence warnings: evidence issues such as
  `possible_evidence_encoding_loss` remain ordinary issues.

## 4. Load checks (offline, before any write)

`verify_staging_full` reads each artifact once (bounded, default 1 GiB),
verifies it exactly as `verify_staging` does, and returns the bytes. Then
`water_alloc.db.plan.build_load_plan` checks, from those bytes only:

* contract version and digest are the supported ones; mode is `legacy`; no
  rule UUID minted; crosswalk not applied (`rejected_unsupported` /
  `rejected_inconsistent`);
* the batch ID recomputes from kind, sheet, digest and declared encoding, plus
  the date format **only when it was supplied**, and the contract digest;
* every record ID recomputes from (source file digest, exact sheet, ordinal),
  and the source digest is the one the manifest declares for that sheet;
* every content digest recomputes from `fields` and `extra` with M0's canonical
  JSON; every disposition follows from issue severities; record shapes are
  valid; records are in M0 order;
* per-sheet staged, quarantined and fragment totals, padding ranges (maximal,
  sorted), exact ordinal coverage of every physical record, per-sheet and
  overall issue counts, and the encoding-loss review list (including Import
  Record IDs) match profile.json;
* crosswalk_proposed.csv equals M0's own `build_crosswalk` output for all
  non-fragment Rule Register occurrences (quarantined parsed rows included),
  row for row and byte for byte; missing, extra, repeated or changed rows are
  rejected. `sheets_using_rule_id` is stored as M0's string, never split.

* **readings recompute (M1A-005):** for every parsed record the plan reruns
  M0's own validation (`stager.record_findings`, then `apply_batch_checks` over
  the whole snapshot) under the file's declared kind and date format, and
  requires the stored `issues`, `normalized`, `legacy_keys` and `disposition` to
  be exactly what M0 produces. It also checks that `fields` + `extra` are a
  partition of `raw_cells` under the file's header profile, and that a
  kind/header mismatch matches profile.json's `kind_header_mismatch` issue.
  Nothing is rewritten: a difference is `rejected_inconsistent`
  (`normalized_mismatch`, `issue_mismatch`, `legacy_keys_mismatch`,
  `disposition_mismatch`, `field_mapping_inconsistent`,
  `header_profile_inconsistent`, `kind_mismatch`, `record_shape_invalid`),
  before any row is written. A kind or date format that M0 v0.1.0 cannot have
  produced is `rejected_unsupported`. Different declared policies over the same
  bytes are different batches and are each accepted with their own readings
  (`%d/%m/%Y` → 2026-04-03; `%m/%d/%Y` → 2026-03-04).

**Boundary: internal consistency, not source authenticity.** The plan proves
that a snapshot is exactly what M0 v0.1.0 would derive from the `raw_cells`,
header profile and declared policies it contains. It cannot prove that those
cells are what the source file holds: the original CSV bytes are not part of
staging, so `source_file_sha256`, `record_sha256`, byte and line locations and
the parse-error reason of a fragment (`raw_text` is checked; the reason text
comes from the CSV parser) are carried as claims and never "revalidated".
Someone who rewrites a cell and recomputes every digest creates a *different,
self-consistent* reading; detecting that needs the archived source (Drive,
later milestones) and its digest.

## 5. Transactions

```
plan = build_load_plan(verified)                       # offline; rejection -> receipt only
BEGIN                                                  # READ COMMITTED, checked
  set_config('lock_timeout', N ms, local)              # bounded wait, 1 ms..1 h
  pg_advisory_xact_lock(first 8 bytes of batch UUID)    # one loader per batch
  existing = SELECT artifact_fingerprint FROM import_batch WHERE batch_id = :b
  same fingerprint   -> INSERT attempt(replayed) + audit; COMMIT       # exact replay
  other fingerprint  -> classify; ROLLBACK;
                        new tx: same lock; attempt(rejected_conflict) + 6 incoming
                        artifacts; verify their digests in the database; audit; COMMIT
  absent             -> INSERT attempt(inserted), batch, artifacts, files, rejected inputs,
                        records + issues (chunks of 500), crosswalk;
                        re-count per sheet/disposition, issues, crosswalk, artifacts,
                        files and the stored fingerprint; audit; COMMIT
```

* **Failure before COMMIT is sent** (exception, constraint violation, lock
  timeout, terminated backend, lost connection): nothing committed. A `failed`
  attempt is recorded in a separate transaction, best effort.
* **Killed process**: the server rolls back the open transaction when the
  client disappears; no receipt can be written. Rerun the load.
* **Failure while COMMIT is in flight**: the outcome is unknown. The loader
  reconnects (READ COMMITTED), waits on the same advisory lock (so the
  original transaction has ended either way) and looks up its own attempt ID.
  * Found **and** it matches what this load sent: outcome, claimed batch ID,
    artifact fingerprint, and for an insert the batch row's fingerprint and
    `load_attempt_id`, for a conflict receipt the six retained artifact digests
    as the database computes them: confirmed (`confirmed_after_reconnect`,
    audit `import.outcome_confirmed`).
  * Found but **anything differs**: `OutcomeUnknownError` with
    `error_code = recovery_mismatch` (exit 3). Nothing is confirmed, audited or
    recorded; the attempt ID is printed for investigation.
  * Absent: it can no longer commit, so a `failed` attempt with
    `commit_not_acknowledged` is recorded.
  * Database unreachable or the lock wait expires: `OutcomeUnknownError`
    (exit 3) prints the attempt ID. Nothing is recorded and no rollback is
    claimed.

**Isolation (M1A-006).** Every loader connection, including recovery and
receipts, is opened with `isolation_level="READ COMMITTED"`, and each
transaction checks `current_setting('transaction_isolation')` and refuses to
continue otherwise (`DatabaseConfigError`). A server or role default of
`serializable` or `repeatable read` therefore cannot change what the lookup
after the lock sees.

**Lock waits (M1A-007).** `lock_timeout_ms` must be an integer from 1 to
3,600,000 (default 30,000); PostgreSQL treats 0 as "wait forever", so 0,
negative values, booleans and non-integers are refused by
`water_alloc.db.limits.check_lock_timeout` in `load_snapshot` and by the CLI's
argument parser, before any connection is made.

**Sealing (M1A-001).** Migration 0004 makes a committed batch immutable as a
*set*, not only row by row: every child insert must come from the transaction
that inserted the batch (`created_txid`, stamped by the database). A later
session, including a second loader, a direct `INSERT` by the runtime role or
the owner, cannot add records, issues, files, rejected inputs, artifacts or
crosswalk rows to it. While the batch is uncommitted, other sessions cannot see
it, so their inserts fail the existence check (23503). Retained conflict
artifacts are sealed the same way against their attempt. Replay, rollback and
retry are unchanged: a rolled-back batch never existed, so the retry creates it
afresh in its own transaction. Attempts and audit events stay append-only and
unsealed: every load, replay, rejection and confirmation adds its own rows.

Recovery lookup:

```sh
uv run walloc db attempt ATTEMPT_ID
```

or, in SQL: `SELECT outcome, claimed_batch_id, artifact_fingerprint FROM
walloc.import_attempt WHERE attempt_id = '...'`. If it is absent, rerun the
same load: an exact replay is always safe.

### Conflict classes (D2)

Every variant of an existing batch ID is rejected; the class explains why
(`water_alloc.db.conflict`):

* `content`: staged.jsonl, quarantine.jsonl or crosswalk_proposed.csv differ.
* `provenance_only`: those are byte-identical **and** every manifest/profile
  difference is on the allowlist (`tool_version`, `inputs/#/file_name`,
  `rejected_inputs/#/file_name`, `profile files/#/file_name`, and the manifest's
  digest of profile.json) **and** both files are canonical M0 JSON.
* `unclassified`: anything else.

Reported paths are redacted: non-schema keys such as sheet names are `*`.

### Conflict evidence is reported only when stored (M1A-004)

The `rejected_conflict` outcome and the message "the incoming artifacts are
retained with attempt …" are returned only after the retention transaction has
committed **and** its six artifact digests were read back from the database.

| What happened | Outcome | `error_code` | Exit |
|---|---|---|---|
| retention committed and verified (also after a lost ack, confirmed on reconnect) | `rejected_conflict` | `artifact_fingerprint_conflict` | 1 |
| retention failed before COMMIT (insert error, trigger, fault, connection lost before COMMIT reached the server and confirmed absent) | `failed` (receipt recorded best effort, `diagnostics.artifacts_retained = false`) | `conflict_retention_failed` | 2 |
| COMMIT sent, acknowledgement lost, database unreachable | outcome unknown | `conflict_retention_unknown` | 3 |
| recovered attempt differs from what was sent | outcome unknown | `recovery_mismatch` | 3 |

A failure message says the artifacts were **NOT retained** and that rerunning
the same load is safe. The stored batch is never touched on any of these paths.

## 6. Roles and local PostgreSQL

| Role | Rights | Used by |
|---|---|---|
| `wa_owner` | owns schema `walloc`; runs migrations | `walloc db migrate` (`WA_DB_OWNER_URL`) |
| `walloc_runtime` (NOLOGIN) | USAGE on schema; SELECT, INSERT on every table | granted to `wa_app` |
| `wa_app` | member of `walloc_runtime` | `walloc db load/show/attempt` (`WA_DATABASE_URL`) |
| `wa_test_admin` | CREATEDB, `pg_signal_backend`, `pg_read_all_stats` | **disposable test server only**; never created on the development server |

Requirements: PostgreSQL 16 (tested: 16.16, image
`postgres:16@sha256:ecbbbb04...46ea`), `server_encoding = UTF8`; the loader
refuses other encodings. Text keys that are ordered use `COLLATE "C"`, so
database order equals Python's code-point order.

Docker (optional; any isolated PostgreSQL 16 with the same roles works):

```sh
# 1. A local env file OUTSIDE the repository and outside synced folders, e.g.
#    ~/.config/walloc/pg.env, defining WA_PG_SUPERUSER_PASSWORD,
#    WA_PG_OWNER_PASSWORD, WA_PG_APP_PASSWORD (and, for db-test only,
#    WA_PG_TEST_ADMIN_PASSWORD; the dev service never receives it).
# 2. Development server (named volume, 127.0.0.1:55432):
docker compose --env-file ~/.config/walloc/pg.env up -d --wait db
# 3. Disposable test server (tmpfs, 127.0.0.1:55433):
docker compose --env-file ~/.config/walloc/pg.env --profile test up -d --wait db-test
```

Provisioning (runs once per data directory, M1A-002/003):

| Script | Mounted into | Creates |
|---|---|---|
| `deploy/postgres/initdb/10-walloc-roles.sh` | `db` and `db-test` (single-file mounts) | `walloc_runtime`, `wa_owner`, `wa_app`, database `wa_dev` |
| `deploy/postgres/initdb-test/20-walloc-test-admin.sh` | `db-test` only | `wa_test_admin` with its test-only grants |

The `db` service's environment holds only the superuser, owner and app
passwords; `WA_TEST_ADMIN_PASSWORD` is set on `db-test` alone, and `db` starts
without any test-admin setting. The scripts read passwords inside psql with
`\getenv` and insert them as quoted literals (`PASSWORD :'owner_pw'`), so no
password appears in a process argument list (`ps`, `/proc/*/cmdline`). They
set `VERBOSITY terse`, `log_statement = 'none'` and
`log_min_error_statement = 'panic'` so an error does not echo the statement
to the client or the server log, and they never enable shell tracing.
`tests/db/test_db_provisioning.py` checks all of this statically, and (with
Docker) renders the real compose configuration with synthetic passwords, starts
throwaway containers from it with a psql argument logger, and checks roles,
grants, argument lists and logs.

Database URLs are read from environment variables only and are never printed
(messages show host:port/database).

**Remediating a development volume initialized before this fix.** The earlier
layout created `wa_test_admin` on `db` as well. Do not delete or recreate the
volume. Check, then remove the role in place, as the superuser, from a shell
that already has the superuser password in its environment (never on the
command line):

```sh
docker compose --env-file ~/.config/walloc/pg.env up -d --wait db
docker compose exec db psql -U wa_superuser -d postgres -Atc \
  "SELECT rolname FROM pg_roles WHERE rolname = 'wa_test_admin'"     # empty: nothing to do
docker compose exec db psql -U wa_superuser -d postgres -Atc \
  "SELECT datname FROM pg_database d JOIN pg_roles r ON r.oid = d.datdba
   WHERE r.rolname = 'wa_test_admin'"                                # must be empty; else stop and ask
docker compose exec db psql -U wa_superuser -d postgres -v ON_ERROR_STOP=1 <<'SQL'
ALTER ROLE wa_test_admin NOLOGIN;
REVOKE pg_signal_backend, pg_read_all_stats FROM wa_test_admin;
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'wa_test_admin';
DROP ROLE wa_test_admin;  -- refuses (and changes nothing) if the role still owns objects
SQL
```

If `DROP ROLE` refuses, leave the role at `NOLOGIN` without grants and report
it; do not run `DROP OWNED`. Then remove `WA_PG_TEST_ADMIN_PASSWORD` from any
env file used only for the development server.

## 7. CLI

```sh
export WA_DB_OWNER_URL=...   # from your local env file; never on the command line
export WA_DATABASE_URL=...
uv run walloc db migrate                      # upgrade to head
uv run walloc db migrate --check              # fail on schema drift
uv run walloc db load --staging OUT --actor "pm-local" --label "register 1, declared m/d/Y"
uv run walloc db show BATCH_ID
uv run walloc db attempt ATTEMPT_ID
```

`--lock-timeout-ms N` bounds the wait for another loader of the same batch
(1 to 3,600,000; default 30,000); 0, negative and non-integer values exit 2
before connecting.

`--actor` is required, non-blank, stored as given and marked unauthenticated;
the OS user name is never captured. Exit codes: 0 inserted/replayed/found;
1 rejected or not found; 2 failed (not committed, including
`conflict_retention_failed`) or configuration error; 3 outcome unknown
(`commit_unacknowledged`, `conflict_retention_unknown`, `recovery_mismatch`).

## 8. Tests and validation

```sh
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run python -B water-allocation-context/design/verify.py
# Integration acceptance (no silent skips): export the WA_TEST_PG_* settings, then
WA_REQUIRE_PG=1 uv run pytest
# or every gate at once:
scripts/ci-local.sh PATH/TO/pg.env
```

`WA_TEST_PG_ADMIN_URL`, `WA_TEST_PG_OWNER_URL` and `WA_TEST_PG_APP_URL` point at
the disposable test server. Each test clones a migrated template into its own
`wa_test_*` database and drops it afterwards (`WA_TEST_PG_KEEP=1` keeps it).
The harness refuses any database not named `wa_test_*`, and refuses to run if
`WA_DATABASE_URL` or `WA_DB_OWNER_URL` name the same server. Without the
settings the PostgreSQL tests are skipped with a visible reason; with
`WA_REQUIRE_PG=1` they fail. The live provisioning checks (marker `docker`)
skip visibly without Docker; `WA_REQUIRE_DOCKER=1` (set by
`scripts/ci-local.sh` whenever Docker is installed) makes that a failure.

Regression tests for the M1a review: `test_db_sealing.py` (M1A-001),
`test_db_provisioning.py` (M1A-002, M1A-003), `test_db_recovery.py`
(M1A-004, M1A-006), `test_db_readings.py` (M1A-005, offline) and
`test_db_limits.py` (M1A-007, offline).

`tests/test_m0_without_db_extra.py` runs M0 import, validate, export and
reconcile with SQLAlchemy, psycopg and Alembic blocked.

## 9. Rollback

* **Code:** `git revert` through a reviewed PR. Never force-push.
* **Schema, disposable databases:** `walloc db migrate --downgrade REV`. A
  downgrade refuses to drop tables that hold rows unless `--allow-data-loss`
  is given. Rehearsed up/down/up in the test suite.
* **0004 (sealing):** `walloc db migrate --downgrade 0003_crosswalk_proposal`
  drops the sealing triggers, their three functions and the `created_txid`
  columns. Removing sealing weakens existing protections, so it refuses while
  `import_batch` or `import_attempt` hold rows unless `--allow-data-loss` is
  given (no rows are deleted; only the protection is removed). Upgrading a
  populated 0003 database stamps every existing batch and attempt with the
  migration's own transaction, so all of them are sealed from then on.
* **Persistent databases:** never downgrade to remove data. Import history is
  append-only; superseding a mistaken load needs an audited batch-status
  decision, which arrives with M1b.

## 10. Deferred decisions and limitations

* **Staging-semantics version (D1, future):** a later M0 release may add a
  `staging_semantics` input to the batch ID, bumped only when staging output
  changes for the same inputs. It must ship with a reader that still accepts
  v0.1.0 batches, golden vectors for both versions and a migration note. Until
  then a tool change that alters records under the same batch ID is a
  `content` conflict and cannot be loaded.
* **M1b follow-up:** M0 reconciliation reports reinterpreted rows as
  `unchanged` (329 of 329 on Register 1, with 69 changed dispositions;
  reproduced here on synthetic data). M1b must compare disposition, normalized
  values, issues and policy separately. A strict `xfail` test records this.
* Attempt receipts for rejected conflicts keep the incoming artifacts (D8);
  retention beyond disposable databases is undecided.
* No migration container: migrations run through `walloc db migrate`.
* Sealing relies on PostgreSQL transaction IDs (`pg_current_xact_id()`, 64-bit,
  epoch-extended, never reused). A superuser can still disable triggers
  (`ALTER TABLE ... DISABLE TRIGGER`, `session_replication_role = replica`); the
  database protects against the application and owner roles, not against a
  superuser.
* Readings are recomputed with M0 v0.1.0's validation; a future M0 whose
  validation changes needs the staging-semantics version above before its
  snapshots can be loaded.
* GitHub Actions is not enabled (D5); the local command above is the CI command.
