# Water_Allocation-Project

Reproducible research workflow for formal within-country water allocation
instruments. This repository contains **milestone M0** (offline data
contracts, legacy workbook import, validation, profiling, deterministic staging
and deterministic CSV export) and **M1a** (optional PostgreSQL storage of
verified staging snapshots). There is no Google Drive, LLM, web application or
network access.

- `water-allocation-context/` is **read-only reference material** (methodology
  Standard v2, architecture proposal, kit contracts and templates).
- Research data never goes into version control. Write outputs outside the
  repository or under the ignored `out/` / `data/` folders.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12.

```sh
uv sync                     # creates .venv and installs dev tools (no runtime deps)
```

M0 has no runtime dependencies. The optional `db` extra (SQLAlchemy Core,
psycopg 3, Alembic) is needed only for `walloc db`; see
`docs/m1a-storage.md` for PostgreSQL setup, roles and commands.

## Quality gates

```sh
uv run ruff format --check .
uv run ruff check .
uv run pyright              # strict mode
uv run pytest
uv run python -B water-allocation-context/design/verify.py   # kit consistency check
# M1a acceptance: with the WA_TEST_PG_* settings exported (docs/m1a-storage.md §8)
WA_REQUIRE_PG=1 uv run pytest
# or every gate at once (starts the disposable test server):
scripts/ci-local.sh PATH/TO/pg.env
# M0 without the db extra
uv run --isolated --no-dev --with pytest --with hypothesis pytest tests --ignore=tests/db
```

## CLI (`walloc`)

Exit codes: `0` success, `1` validation failed / export blocked, `2` input or usage error.
The `walloc db` commands (M1a) are described in `docs/m1a-storage.md` §7.

### Import legacy workbook exports

Every input names its kind, its workbook sheet and its path. Encoding is
`auto` (UTF-8 BOM or strict UTF-8) unless declared; Windows-1252 must be
declared per sheet. Undecodable bytes are an error — there is no fallback.

```sh
uv run walloc import \
  --input rule_register "Register 1" /data/legacy/register1.csv \
  --input rule_register "Register 2" /data/legacy/register2.csv \
  --input search_log    "Search Log" /data/legacy/search_log.csv \
  --encoding "Register 1" cp1252 \
  --out /data/staging/2026-12-19
```

Output:

```
OUT/deterministic/   manifest.json  staged.jsonl  quarantine.jsonl  profile.json
                     crosswalk_proposed.csv  artifacts.sha256
OUT/operational/     run-<UTC>-<batch>.json   (timestamps, duration, argv)
```

Legacy dates such as `9/28/2026` are read only when the sheet's format is
declared: `--date-format "%m/%d/%Y"` for all inputs, or
`--sheet-date-format "Register 1" "%d/%m/%Y"` per sheet. The raw value is kept;
the ISO value goes to `normalized`. Undeclared non-ISO dates are quarantined,
never guessed.

Re-running the same inputs into the same directory reports `identical_rerun`
and leaves the deterministic artifacts untouched. A different batch is refused
unless `--overwrite` is given.

### Strict validation of a newly generated export

```sh
uv run walloc validate --kind rule_register path/to/new_export.csv
```

### Deterministic export

```sh
uv run walloc export --staging OUT --kind rule_register --out exports/rules.csv
# legacy rows that do not meet the strict contract can be snapshotted as-is:
uv run walloc export --staging OUT --kind rule_register --sheet "Register 1" \
  --legacy-snapshot --out exports/register1_snapshot.csv
```

Export and reconcile first verify the staging directory (artifact presence,
manifest, checksums, counts, batch identity, JSONL structure) and stop with
exit code 2 on any problem, leaving existing outputs untouched. `--sheet` must
name a sheet of the import batch, and `--kind` a
dataset that was imported. Quarantined records are never exported; a selection
whose records are all quarantined is blocked, and every report states how many
records were selected, exported and excluded. The CSV and report are published
as a recoverable pair (see `docs/m0-import-and-contracts.md` §12).

Exports are canonical UTF-8 without BOM (`--bom` adds one for Excel), CRLF, minimal quoting, in exact contract
column order, using the raw source values. A report (`<out>.report.json`)
lists formula-like cells, which are never altered.

### Reconcile a modified re-import

```sh
uv run walloc reconcile --old OUT_v1 --new OUT_v2 --out reconcile.json
```

Proposes `unchanged` / `modified` / `ambiguous` / `added` / `removed` matches.
Nothing is merged, deleted or re-identified.

### Demonstration inputs

```sh
uv run python tests/synthetic.py /tmp/wa-demo-in   # fictional data only
```

## Documentation

- `docs/m0-import-and-contracts.md` — contract, identity model, field levels,
  issue codes, determinism and reconciliation.
- `docs/m1-migration-strategy.md` — the M1 plan (with M1a retractions).
- `docs/m1a-storage.md` — M1a schema, constraints, load protocol, recovery,
  roles, commands, rollback and limitations.

## Layout

```
src/water_alloc/
  contracts/contract.json   single authoritative contract (synced with the kit by test)
  contracts/model.py        contract loader, Kind
  contracts/validation.py   strict and legacy validation, issue codes, batch checks
  legacy_import/            reader, stager, profile, crosswalk, reconcile, pipeline
  export/csv_writer.py      deterministic CSV writer and kind guard
  db/                       M1a: schema, load plan, loader, conflicts, migrations
  cli.py                    walloc entry point
tests/                      synthetic fixtures and tests
tests/db/                   M1a PostgreSQL integration tests and harness
compose.yaml, deploy/       optional local PostgreSQL 16 (127.0.0.1 only); initdb/ is shared,
                            initdb-test/ is mounted into the disposable db-test service only
```
