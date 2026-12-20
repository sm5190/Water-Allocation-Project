# M0 — Contracts, legacy import, staging and export

Status: implemented for engineering review. Methodology references are to the
Standard v2 printed pages ("S p.N") and the Architecture proposal ("Arch §N").

## 1. Single authoritative contract

`src/water_alloc/contracts/contract.json` is the only machine-readable contract
used by code.

| Section | Origin | Kept in sync by |
|---|---|---|
| `headers`, `allowed`, `additional_allowed_patterns` | Copied verbatim from `water-allocation-context/design/contracts.json` | `tests/test_contract.py::test_kit_sections_are_identical_to_the_reference_contract` |
| `fields` (type, level, legacy_blank) | M0 engineering extension (proposal, see §4) | field order must equal header order (checked at load) |
| `conditional_rules` | M0 extension derived from S p.15 | tests |
| `header_aliases` | M0 extension (Arch §01 header spelling notes) | tests |

Header-only exports are byte-identical to the kit `templates/*.csv`.

## 2. Identity model

| Identifier | Scope | How it is formed | Stable when… |
|---|---|---|---|
| **Import Batch ID** | One import over a set of inputs | UUIDv5 over the sorted (kind, sheet, file SHA-256, declared encoding) plus the contract SHA-256 | same input bytes, sheets, encodings and contract (argument order is irrelevant) |
| **Import Record ID** | One physical record in one file version | UUIDv5(file SHA-256, sheet, physical ordinal) | the file bytes and sheet name are unchanged |
| **Persistent Rule UUID** | One logical research rule across revisions | **Not minted in M0.** Field is present and `null`. Minted once at M1 acceptance; never derived from file content | forever, once minted |
| **Workbook Rule ID** | Legacy/sequential `Rule ID` cell | Raw string, never rewritten | n/a (legacy IDs collide across registers, Arch §02) |
| **Provision ID** | Sibling grouping cell | Raw string, never rewritten | n/a |

Why import IDs are not rule identities: editing one cell changes the file
digest, which changes every Import Record ID in that file. A logical rule must
survive such edits, so its identity is assigned later and linked to import
records through the crosswalk and reconciliation, never computed from content.

Ordinals count physical CSV records after the header (1-based), including
empty padding and malformed fragments, so they are stable against how a
record is later classified.

## 3. Reconciling later imports of modified files

`walloc reconcile --old A --new B` compares two import outputs within the same
kind and sheet and *proposes*:

1. `unchanged` — identical content digest (`content_sha256` over raw fields +
   extra columns). Carry forward the existing persistent identity at M1.
2. `modified` — same legacy key, unique on both sides (Rule Register:
   Rule ID + Provision ID + Country; Search Log: Country + Assigned
   Jurisdiction; Historical: Country + Exact Document Title). Changed fields
   are listed. At M1 this becomes a candidate new **revision** of the same
   logical rule, subject to human confirmation.
3. `ambiguous` — the key is not unique on one side. PM review; no pairing.
4. `added` / `removed` — no counterpart. Never auto-created or auto-deleted.

The output always has `"applied": false`. No logical record is merged or
duplicated automatically.

## 4. Field levels (proposal for Sameer/PM confirmation)

* `mandatory` — strict: must be non-blank (use `N/A`, `Not stated`, `Unclear`,
  `None` or `Not shown` per S pp.5, 14–15). Legacy: blank is an **error
  (quarantine)** when `legacy_blank = quarantine`, otherwise a **warning**.
* `conditional` — required only when its rule applies (Search Log discovery
  fields when status is Discovery/Collection Complete, S p.15).
* `optional` — may be blank. Currently only the Search Log chat link and its
  date, pending the decision on API runs without a shareable chat (H §7).
  They stay optional for legacy staging (`discovery_provenance_unresolved`,
  info). For strict publication, a Discovery/Collection Complete row without
  them is an **error**: the provenance requirement is kept open, not
  satisfied by inference, and no URL is ever generated.

Legacy quarantine-level blanks:

* Rule Register: Rule ID, Provision ID, Country, Source Document, Affected
  User / Use, Allocative Action, Exact Original-Language Evidence, Source
  Location.
* Search Log: Country, Assigned Jurisdiction.
* Historical Source Log: Country, Exact Document Title.

A blank Search Log `Country Search Status` is a warning meaning "unknown"
(Arch §02), not a quarantine.

## 5. Dispositions and preservation

| Disposition | Rule | Stored |
|---|---|---|
| empty padding | every cell is exactly `""` | counted, ordinal ranges in profile (bytes remain in the original file, referenced by digest and offset) |
| staged | no error-level issue | `staged.jsonl` |
| quarantined | at least one error-level issue | `quarantine.jsonl` with all raw cells, or `raw_text` for a malformed fragment |

Each record keeps `raw_cells` (exact cell list), `fields` (contract field →
raw value, `null` if the column is absent), `extra` (unexpected columns and
overflow cells), `normalized` (typed values only when unambiguous), `issues`,
byte range, physical lines and `record_sha256` of the exact source bytes.
Nothing is trimmed, converted, translated or corrected. Whitespace-only rows
are not treated as padding.

## 6. Issue codes

Severity is (legacy, strict). Errors quarantine in legacy mode and block strict
validation/export.

| Code | Legacy | Strict | Meaning |
|---|---|---|---|
| mandatory_blank | error / warning per field | error | mandatory field blank or column absent |
| conditional_blank | warning | error | conditionally required field blank |
| date_invalid / date_ambiguous / date_non_iso | error | error | not an unambiguous valid ISO date and no declared format reads it; never guessed |
| date_declared_format | info | n/a | read with the sheet's declared legacy format; raw kept in `fields`, ISO in `normalized` |
| vocab_unknown | warning | error | not a controlled value (bare `Other` Periodicity included); raw kept, never translated or mapped |
| vocab_variant | warning | error | differs only by case/spacing; suggestion reported, not applied |
| rule_id_not_positive_integer, provision_id_format, initials_format, year_format, operative_date_format, url_format, source_file_naming, hours_format | warning | error | format problems |
| pdf_page_missing | warning | error | PDF source without `PDF p. N` (S p.14) |
| additional_info_needed | info | info | "Additional information needed:" recognised in Plain-Language |
| additional_info_misplaced | warning | error | that note in another field (S App D p.36) |
| unclear_without_needs_review | warning | error | `Unclear` with Review Flag Clear (S p.5) |
| issue_flag_inconsistent, completion_predicate_unmet | warning | error | Search Log consistency (S p.15) |
| formula_like | warning | warning | starts like a spreadsheet expression (`=`, `@`, TAB, CR, or `+`/`-` not followed by a plain quantity); reported, never altered |
| signed_numeric_value | info | info | ordinary signed quantity such as `-20%`, `+34 hm³`, `-5 m³/s`; reported separately, never altered |
| possible_evidence_encoding_loss | warning | warning | evidence contains U+FFFD or a run of two or more `?` that does not simply end a word (`???? ????`, `extracci??n`); preserved exactly, never reconstructed, listed in `profile.json` under `possible_evidence_encoding_loss.review_required` |
| discovery_provenance_unresolved | info | error | Search Log chat link/date blank on a Discovery/Collection Complete row |
| unicode_not_nfc, surrounding_whitespace, hours_not_half_step | info | info/warning | observations only |
| rule_id_duplicate_in_sheet, rule_id_cross_sheet_collision | warning | error | never merge by Rule ID |
| country_name_variant | warning | error | same country spelled differently; not unified |
| cell_count_short / cell_count_long / csv_parse_error | error | error | structural damage |
| kind_header_mismatch | error | error | header belongs to another export kind |
| header_* , unexpected_column, bom_present, line_endings_mixed, declared_cp1252_but_valid_utf8 | file-level | | header and encoding observations |

### Issue categories

Every issue carries a `category` so reviewers can separate three different
kinds of problem (`ISSUE_CATEGORY` in `validation.py`, every code covered by a
test):

| Category | Meaning | Typical handling |
|---|---|---|
| `structural` | The bytes or record shape cannot be read reliably: CSV parse errors, short/long rows, missing header, header of another kind, duplicate columns, undecodable encoding | quarantine; repair the source export |
| `legacy_inconsistency` | Readable but departs from the contract: blanks, format problems, unknown or variant vocabulary, non-ISO or ambiguous dates, Rule ID collisions, country spellings, formula-like cells, header variants | staged with warnings where recoverable; quarantine only when a value cannot be read without guessing or a key field is blank |
| `research_uncertainty` | The researcher or source records doubt: `Additional information needed:`, `Unclear` without Needs Review | never "fixed"; routed to human review |
| `unresolved_requirement` | A methodology requirement whose representation is still an open decision (discovery provenance for API runs) | blocks strict publication; never satisfied by inference |
| `observation` | Facts about bytes and formatting: BOM, NFC, whitespace, line endings, declared-format dates, signed numbers | informational |

### Declared legacy date formats

Workbook exports often write dates such as `9/28/2026`. A sheet may declare
its format (`--date-format FMT` for all inputs, `--sheet-date-format SHEET FMT`
per sheet). Supported formats name day, month and four-digit year exactly
once: `%m/%d/%Y`, `%d/%m/%Y`, `%Y/%m/%d`, `%m-%d-%Y`, `%d-%m-%Y`, `%d.%m.%Y`,
`%m.%d.%Y`.

* With a declared format, a matching value is normalized to ISO in
  `normalized` and the raw value stays in `fields`, with a
  `date_declared_format` note. A value that matches neither ISO nor the
  declared format is `date_invalid` (quarantine).
* Without a declared format, `03/04/2026` is `date_ambiguous` and `9/28/2026`
  is `date_non_iso`; both quarantine and nothing is guessed.
* The declared format is part of the Import Batch ID and the manifest.
* Strict validation refuses declared formats. New exports must use
  `YYYY-MM-DD`, so a strict export of legacy rows with non-ISO raw dates is
  blocked; `--legacy-snapshot` exports the raw values unchanged.

## 7. Encoding and line endings

* `auto`: a UTF-8 BOM is detected; otherwise strict UTF-8. Failure is an error
  telling the user to declare the encoding. There is no silent fallback.
* Exports default to canonical UTF-8 **without** BOM; `--bom` writes UTF-8
  with BOM for Excel. Each mode is byte-deterministic and re-imports to the
  same fields (tested).
* `cp1252` must be declared. Undefined bytes are rejected, a BOM with cp1252
  is rejected, and valid-UTF-8 non-ASCII content declared as cp1252 is flagged.
* Lines are split on LF only, so embedded CRLF/LF/CR inside quoted evidence is
  preserved exactly. Byte offsets are proven by re-encoding.
* The kit `SyntheticRules.csv` uses CRLF; its import → export is byte-identical.

## 8. Historical isolation

A record's `kind` is fixed by the declared input. If a file's header matches
another kind better than the declared one, every record is quarantined with
`kind_header_mismatch` and not validated as the declared kind. The export
writer refuses any record of another kind and raises
`HistoricalRecordRejectedError` for a historical record offered to the Rule
Register.

## 9. Determinism

`OUT/deterministic/` contains only data artifacts. Canonical JSON (sorted keys,
UTF-8, LF), stable record order (kind, sheet, ordinal), no timestamps, no
absolute paths. `artifacts.sha256` lists each artifact digest. Timestamps,
durations, platform and argv go to `OUT/operational/`. The batch ID depends on
inputs and contract; artifact bytes additionally depend on the tool code, so a
changed tool on the same batch is reported as a conflict instead of silently
replacing artifacts.

## 10. Duplicate inputs

Policy (independent of argument order):

* Byte-identical files declared with the **same** kind, encoding and date
  format are one input. The copy with the lexicographically smallest sheet
  name is kept; every other copy is listed in the manifest's
  `rejected_inputs` with sheet, SHA-256, reason, kind, file name, size,
  encoding and date format. Batch ID and all artifacts are therefore the same
  whatever order the inputs are given in.
* Byte-identical files declared with a **different** kind, encoding or date
  format are a conflict: the result would depend on which reading wins, so
  the import is refused (`InputError`, exit 2).

## 11. Staging integrity

Export and reconciliation read staging only after `verify_staging`
(`legacy_import/integrity.py`) passes. It requires every artifact, the
manifest schema `water_alloc.import_manifest/1` and its structure, an exact
`artifacts.sha256` listing whose digests match, manifest digests that agree,
the profile's batch ID, well-formed JSONL, record counts and dispositions that
match the manifest, records whose batch, sheet and kind agree with the
manifest, and unique Import Record IDs. Any failure is a
`StagingIntegrityError` (exit 2) raised before anything is written. Existing
exports and reconciliation reports are replaced only by complete temporary
files, and an unreadable existing manifest is never overwritten by an import.

JSONL records are separated by the byte LF only. U+2028, U+2029, U+0085 and
the other characters that `str.splitlines()` treats as line breaks are
ordinary characters inside evidence and survive import, loading,
reconciliation and export unchanged.

## 12. Export scope, quarantine and publication

### Scope

Every export request is resolved against the verified manifest first:

| Request | Result |
|---|---|
| `--sheet` not in the batch (typo, or a rejected duplicate) | exit 2, nothing written |
| `--sheet` of another kind (including a historical sheet for the Rule Register) | exit 2, even if the sheet has no records |
| no `--sheet`, and the kind was not imported at all (absent dataset) | exit 2, nothing written |
| sheet or kind imported but with no records at all (genuinely empty) | header-only CSV, exit 0 |
| every selected record is quarantined | blocked, exit 1, nothing written |
| some selected records are quarantined | staged records exported under the usual strict validation; exclusions disclosed |

Quarantined records are never exported. Every report (and every blocked
result printed on stdout) states `scope`, `selected_records`,
`exported_records`, `excluded_quarantined_records` and
`excluded_quarantined_import_record_ids`. The `candidate_records` count is the
selected total minus quarantined records. When validation blocks the export,
`exported_records` and `rows` are both zero, even if candidates were present.

`--legacy-snapshot` skips strict validation of the staged records only. It
still never includes quarantined records, and it is blocked in the same way
when every selected record is quarantined, because a header-only file would
misrepresent the dataset.

### Recoverable publication (M0-007)

The CSV and its report are published by `water_alloc.export.publish`:

1. Both new files are written and flushed to uniquely named temporary files
   (`.<name>.<random>.tmp`) in the destination directory, so no existing
   file, including someone else's temporary file, is overwritten.
2. Each existing previous file is copied to a uniquely named backup
   (`.<name>.<random>.bak`); the previous file stays in place.
3. The CSV, then the report, are replaced one at a time (each single
   replacement is atomic on a local filesystem).
4. If a replacement fails, every destination already replaced is restored
   from its backup, or removed if it did not exist before, and the command
   exits 2 with a `PublicationError`.
5. If restoration fails, a `RollbackError` names the affected files and the
   backups, which are kept for manual recovery. It is never silent.
6. Temporary files and backups created by the call are removed.

This is **not** an atomic multi-file transaction. Remaining limitations:

* A process crash, forced termination or power loss between the two
  replacements can leave the new CSV beside the previous report. The report
  records the CSV's `sha256`; consumers must check it to detect a mismatched
  pair.
* A crash can leave `.tmp`/`.bak` files, which are not cleaned up
  automatically. They are safe to delete once the pair is checked.
* Directory entries are not fsynced. Synced folders (OneDrive and similar),
  network shares and antivirus locks can make replacements fail or behave
  less atomically; such failures are reported, not hidden.
* Concurrent exports to the same path are not coordinated.

The reconciliation report is a single file and uses the same mechanism.

## 13. Rollback (Git-based, non-destructive)

Rollback never deletes `.git`, user files, research documents, `.env` or
`.secrets/`.

* **Before merge:** M0 lives only on `feature/m0-contracts`. Rejecting it means
  closing the pull request; `main` is unaffected. Locally:
  `git switch main`.
* **After merge:** `git revert -m 1 <merge-commit>` on a branch, reviewed via a
  pull request. History is never rewritten and nothing is force-pushed.
* **A single bad commit on the branch:** `git revert <commit>`.
* **Generated outputs** (`out/`, staging, exports) are ignored by Git and
  disposable; remove only the specific output directory you created.
* **Environment:** `uv sync` recreates `.venv` from `uv.lock`; nothing outside
  the project is installed.
