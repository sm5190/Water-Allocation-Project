# First assignment for Claude Code

Read Architecture.md, contracts.json and the included project methods PDFs. Implement M0 only in the project repository. Inspect existing code and test conventions first. Keep raw research data outside Git. No live credentials, paid calls, Drive writes or changes to source files are needed.

## Deliverable

Build an offline importer and validator with a CLI that accepts explicit register and search-log paths. Use stable file digests and record ordinals, preserve raw bytes, stage all rows, identify ID collisions and provide a machine-readable summary by sheet, country and issue. Keep legacy acceptance separate from strict new-export validation. Preserve unknowns and generate a proposed crosswalk without applying it. Detect exact reruns. Do not automatically merge distinct source rows or overwrite legacy IDs.

## Tests and demonstration

1. Run python verify.py from this kit with PyYAML and jsonschema installed. This checks design artifacts only.
2. Use SyntheticRules.csv as two fictional outcomes for one provision. Add fixtures for ambiguous dates, repeated IDs across sheets, duplicate imports, empty padding, partial records, multiline evidence, non-Latin script, formula-like text, a nonnumeric priority and missing PDF page. Assert round-trip fidelity.
3. Replay a 682-sibling fixture. Assert stable identity, order, pagination and row count. Reject historical input to the current rule path.
4. When authorized local originals are mounted, compare counts against Architecture section 02. Original student data and chat links are intentionally excluded from this kit. Report any unavailable dataset or changed count explicitly. Never hardcode the counts as importer logic.
5. Provide a small redacted demonstration, exact commands, test results, changed files, unresolved decisions and rollback instructions. Stop at the M0 review.

## Engineering review record

- Revision and milestone
- Requirements covered and acceptance evidence
- Commands independently rerun and observed result
- Findings by severity, file and line, reproducible trigger, impact and fix
- Research integrity, migration and privacy risks
- Verdict of accept, revise or block
- Decisions needed from Shutonu or Sameer

## Package guide

Architecture.md is the editable report. diagrams contains Graphviz DOT sources and scalable SVGs. The OpenAPI 3.1 draft defines the API boundary. Polymorphic item fields and decision changes require per-kind application validators before M1. The CSV headers and controlled lists are in contracts.json. The historical header is derived from Appendix E. The included methods PDFs are for the project team. No external publication or provider connection is part of this handoff.
