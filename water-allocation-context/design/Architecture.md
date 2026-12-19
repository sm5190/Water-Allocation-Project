# Global water allocation
## Production architecture and developer specification

**Sameer research project   /   Design baseline 1.0   /   19 December 2026**

Build a country-by-country evidence system. Its most important user action is opening a rule and checking the exact passage, table or schedule that supports it. Every component should make that action reliable, even after a source changes online.

### Recommended build

Use a single Python application with a FastAPI web process, a separately scalable worker pool and PostgreSQL. Store original documents and raw discovery outputs in Google Drive. Keep workflow state, evidence pointers, human decisions and export history in PostgreSQL. Run parsing in an isolated process. Start with one Spain assignment in a sandbox.

**Release boundary.** A model can propose a source, a status assessment or a rule. A verified source and a recorded human check support a published row. An ambiguous source can remain an issue while other documents progress.

### Reading guide

Pages | Decision or deliverable
---|---
2 to 4 | Source precedence, data audit, functional requirements
5 to 9 | Deployment, workflow, legal status, document processing, user actions
10 to 12 | Relational design, archive and storage estimates
13 to 16 | API, workbook contracts, worked example and recovery
17 to 19 | Service targets, evaluation, implementation and approvals

### Working agreement

Shutonu owns scope, budget, milestone acceptance and release. Sameer resolves research-method questions. Claude Code implements one reviewed increment at a time. The senior engineering review examines diffs, migrations, test evidence, failure handling and output samples. A review concludes with accept, revise or block, with reasons and reproducible checks.

This is a proposed build and acceptance baseline. No deployment, live Drive inventory, provider benchmark or legal determination is implied.

---
# 01   What governs the build

Reference | Controlling use
---|---
S · Collection Procedure v2 | Pages 3 to 10 define scope, stopping and workflow. Pages 11 to 16 define fields and QA. Appendices A to E, pp. 23 to 51, define prompt and output contracts.
P · Global Priority Ranking | Opening methodology, ranked table and “Recommended test-drive country” guide prioritization. The 195-state universe is separate from approved assignments.
W · Workbook exports | START HERE, Register 1, Register 2, example register and Search Log establish headers, user workflow and legacy test cases. CSV cannot establish live formulas, permissions or dropdown rules.
H · Complete Handoff | Sections 5 to 8 and 12 to 14 preserve the global-first decision, operating assumptions and unresolved policy choices.
D · Two project images | Clean Connectors defines component responsibilities. Legal Status Resolver defines routes and evidence checks. The diagrams below refine both for implementation.

### Resolve discrepancies explicitly

* **Search order.** The footer of Clean Connectors suggests repository first. Use S pp. 6 to 8 and H §5. Search broadly within the assigned country first. Run independent AQUALEX screening afterwards. Preserve Prompt C exactly once.
* **Missing implementation details.** Follow S p. 8 and Appendix D pp. 36, 47 over the less specific checklist on p. 16. Put the required second sentence only in Plain-Language Rule Description.
* **Inference.** Page 5 flags inferred values more strictly than Appendix D. Record supporting context and route inferred fields to review pending a policy decision. Never compute a missing input.
* **Controlled fields.** START HERE permits custom entries for Other. Capture the explanation separately and validate strict Appendix D values on export. Resolve unsupported custom mappings before release.
* **Historical ambiguity.** Appendix E permits Historical status unclear. The resolver holds ambiguous status separately. Require an explicit documented retention decision before routing such a record to E.
* **Header spelling.** Use the actual Search Log header AQUALEX/FAOLEX Cross-Check. The historical header follows Appendix E with the line break in Operative-Period removed.

---
# 02   What the workbook changes

**A direct audit of the five CSV exports** used populated Country cells for row counts. The two main registers share the same 23 headers. Counts below describe these snapshots only.

Source | Observed | Engineering consequence
---|---|---
Register 1 | 329 rows, 14 countries, 52 distinct Source File strings | Preserve original row identity and encoding.
Register 2 | 1,606 rows, 8 countries, 39 filenames, 56 Needs Review | Paginate review and index by flag, version and provision.
Combined | 1,935 rows, 22 countries, 91 filenames, 1,629 distinct Rule ID strings | 306 IDs appear in both registers. A merge on Rule ID would lose records.
Spain examples | 11 rows | Keep as examples outside production. Verify against originals before scoring.
Search Log | 10 populated rows. 7 Collection Complete, 1 Discovery Complete, 2 blank statuses | A blank means unknown. Missing search records require reconciliation.

### Migration contract

1. Preserve original bytes, checksum, sheet identity, encoding, CSV record ordinal and import timestamp. Parse quoted multiline values. Detect the UTF-8 BOM on Register 2. Register 1 and the examples decoded with Windows-1252 in this audit. Have a reviewer confirm language fidelity before accepting imports.
2. Stage with unique (file digest, sheet, record ordinal). Ignore wholly empty lines. Quarantine partial records, malformed dates, unknown vocabularies and ambiguous names. Keep original text beside normalized values. Never fill missing metadata from another country.
3. Use internal UUIDs and a permanent legacy-to-release crosswalk. Report every conflicting ID for PM review. Preserve existing workbooks. Allocate new sequential IDs only under a locked target workbook counter after reconciling the approved starting point.
4. Resolve each filename against Drive by country, version and content. A filename alone cannot establish file identity, availability or size.

### Design for uneven workloads

A single Register 2 filename accounts for 1,134 rows. A single provision, Israel_WaterRules5736_P44, groups 682. Build a fixture with 682 siblings. Verify no collapse, truncation or repeated IDs across page boundaries. Neither count alone proves an error.

---
# 03   Functional requirements

Each row is a release test. S references are printed pages. Engineering controls extend the research procedure.

ID | Required behavior | Observable acceptance
---|---|---
F01 | Import ranked countries and authorized assignments separately. Track jurisdiction, languages, owner and date. P, S15 | Unassigned countries never start. An overlapping active assignment raises a conflict.
F02 | Run A v1 once per country campaign in English and relevant local terms. S6, 23 to 26 | Persist map, raw response, links, exact model, date, prompt hash and jurisdiction gaps. Zero final rules.
F03 | Verify identity, issuing body, scope, source and version. S6 to 9 | Prefer primary text. Record one targeted recovery and all failures. Archive eligible copies immediately.
F04 | Screen independent AQUALEX results with B, then run C once. S7 to 8 | Preserve raw list, categories and C input. New leads return to verification. No repeated broad search.
F05 | Resolve status as of collection date. S7 to 9, D | Archive current and historical separately. Hold unresolved cases. No age-only classification.
F06 | Log encountered allocation-relevant history via E. S47 to 51 | One row per retained unique document. Zero D tasks for historical versions.
F07 | Parse eligible versions with D. S8, 32 to 47 | Account for all pages and tables. Emit candidates, missing inputs and separate downstream leads.
F08 | Verify evidence and split outcomes. S8, 11 to 16 | Reviewers can correct, reject, verify or flag. Unchecked rows cannot enter a release.
F09 | Track assignment progress, issues, hours and QA. S15 to 16 | One Search Log row per assignment. Never equate a completed worker task with completed collection.
F10 | Publish consistent snapshots and provenance. W, S51 | Exact 23, 16 and 11 column outputs. A retry gives the same IDs and bytes.
F11 | Pause, resume, cancel, inspect costs and recover failed work. H11 | Pause prevents new paid calls. Resume continues at the last committed step.
F12 | Import and compare prior data without overwriting it. W | Reimport is idempotent. Every legacy row is accounted for as staged, accepted or quarantined.

---
# 04   Deployment architecture

![Deployment and integration boundaries](diagrams/platform.svg)

**Blue** identifies entry points and external systems. **Green** identifies execution modules. **Gold** identifies durable storage. The database supplies the task queue shown in the original design. The diagram shows dependencies. The next page defines order.

### Deployment units

* **Web.** Server-rendered research UI with FastAPI and a typed REST surface. Authenticate via institutional OIDC. Check project and assignment membership on every read, write and download. Browser requests only enqueue long work.
* **Workers.** One versioned package with independent discovery, acquisition, status, extraction and export handlers. Separate queues and concurrency limits for network and CPU work. Use PostgreSQL transactions for state changes and next jobs. This avoids a second broker during the pilot.
* **Parser.** Short-lived, network-disabled child with read-only input, bounded RAM, CPU, time and scratch space. Return page artifacts and diagnostics. Isolate damaged files from the API process.
* **Integrations.** Define interfaces for search, repository import, model generation and Drive storage. Support saved response fixtures and manual repository list upload from day one. No dependency on an undocumented repository endpoint.

### Initial operating envelope

Proposed starting point per environment is one 2-vCPU web instance, one 4-vCPU / 8 GB worker host with two parser slots and a managed PostgreSQL instance. Run staging and production with distinct identities, databases and Drive roots. Add workers when queue wait grows and provider budgets allow. Consider a separate broker only after measuring database contention.

---
# 05   Country workflow

![Country data flow](diagrams/flow.svg)

The final routing fan-out includes previously archived A sources. Each verification pass uses the same resolver. The release step joins all required branches, including empty branches with explicit completion receipts.

**A input.** Country, scope, languages, priority leads and approved prompt. Record national, province, domestic inter-state, basin, aquifer and district coverage as found, checked without leads, inapplicable or unresolved. Include drought, reserves, groundwater and operational schedules.

**B and C.** Attach independent results with URL, search date, section, title, description and available date. Classify likely current, important unclear, historical or unlikely. Send categories 1 and 2 to C explicitly as unverified alongside the initial map. Store incremental discoveries by origin even when several leads resolve to one version.

**Bounded work.** One direct title or issuer check after a failed lead. Follow a named downstream instrument one level only, including leads found during D. Save repeated-order indexes for mentor follow-up. Do not chase every permit or backfill history. A new eligible lead reopens affected checks without repeating A or C.

---
# 06   Legal status and version control

![Status resolver](diagrams/resolver.svg)

### Decision record

Persist version ID, collection date, assessment timestamp, evidence URL and locator, verbatim supporting language, issuing body, effective interval with date precision, conflicts, assessor, policy version and reason. Retain previous decisions. Keep instrument status, document version and rule wording in separate fields.

Route | Evidence and permitted action
---|---
Current | Supported in-force or operative text. Prefer official consolidation. Archive, verify digest and allow D on supported passages.
Likely current | Credible operative indications with incomplete confirmation. Archive in Current. Allow candidate work with a visible warning. Require a recorded eligibility decision before release and flag residual uncertainty.
Historical | Explicit repeal, replacement or elapsed operative period with support. Only relevant versions encountered in ordinary work go to E. Retain successor link if available.
Unclear | Conflicting evidence, unknown amendment scope or draft-only text. Hold with evidence, create status task and continue other sources. Never infer currency from a new publication date.

**Partial amendment test.** A current law has an amended table and an unchanged article. Prefer a verified consolidated text. Otherwise link amendment to the earlier version, block the disputed table, and permit only independently verified operative passages. An old law may still be current.

**Change control.** A new assessment invalidates affected pending approvals and export readiness. Keep released snapshots immutable and issue a dated correction with affected rule IDs. Moving a file alone never changes eligibility.

---
# 07   Inside the extraction module

![Processing a verified version](diagrams/parse.svg)

**Inputs.** A verified version, archive receipt, language, eligible scope, D prompt revision and processing profile. For webpage-only evidence use heading, anchored text and capture time in place of a page number.

**Page accounting.** Start with PyMuPDF text and positions. Use table extraction for grids and selective OCR for scanned pages. Persist viewer page, printed page, rectangle, row and column, units, header hierarchy and footnotes. Preserve original bytes. A missing page or broken multi-page header creates a task, never a silent pass.

**Model boundary.** Split by article or table, repeat relevant headers, retain offsets and join overflows deterministically. A model returns structured candidates linked to supplied span IDs. The application copies source evidence from those spans. A reviewer checks scans and transcriptions visually. Reconcile overlaps using version, provision, user, outcome, condition and evidence coordinates.

**Output.** Candidate revisions with evidence, a page coverage report and a separate lead list with instrument, referring provision and reason. No model may commit final IDs or publish. For major texts a person checks the contents and headings for omissions, including documents yielding zero candidates.

---
# 08   People and review screens

![User interactions](diagrams/review.svg)

### Screen behavior

**Portfolio.** PM selects ranked country, assignment, authorized researcher, languages, collection date and spend ceiling. Show stage, coverage, blocked items, source counts and cumulative spend per run.

**Source desk.** Researcher compares A, B and C leads, merges duplicates with a reason, checks title and issuer, reviews status evidence and opens the actual saved copy. Show recovery count and lead depth. A rejected suggestion remains auditable.

**Rule desk.** Show original page or heading on the left and editable source-faithful fields on the right. Display all sibling outcomes, article, version, translation, completeness and flag. Save corrections as revisions. A stale edit returns a conflict and shows the intervening changes.

**Closeout.** Researcher completes checks and records issues. A verified row may still need review. A researcher may verify their own work under S p. 9. Mentor spot checks focus on flagged cases. A correction returns to the desk and a rejected candidate closes with a reason. PM release is a proposed operational control, separate from research completion.

---
# 09   Relational model

![Principal record relationships](diagrams/model.svg)

### PostgreSQL invariants

* **Assignment** is unique on campaign, country and jurisdiction. A country campaign shares one A and C receipt across its assignments. Run pins policy, date, prompt bundle and cost limit. A lead carries origin, parent, depth, original URL and verification outcome.
* **Instrument** is a logical legal work. Version is a dated text or captured webpage with an immutable digest. Preserve multiple retrieval URLs. Many leads may resolve to one version. Assessment belongs to a version and as-of date. Only one active decision per scope and date.
* **Provision** is unique on version and stable document anchor. Each rule has an internal UUID and append-only revisions. Evidence joins a revision to one or more spans in that version. Decision pins revision, assessment, reviewer, time and reason.
* **Release** freezes the assignment set, exact revisions, search records, historical entries and file hashes. Keep a unique workbook-to-rule ID mapping. A historical entry is unique per retained document in the dataset. Index jobs by state and due time, reviews by assignment and flag, leads by run and origin.

---
# 10   Drive archive and provenance

**Google Drive holds the actual research files.** PostgreSQL indexes ownership, retrieval, checksums, eligibility and workflow. No folder scan is needed to populate the UI.

Relative to Data/{Country}/ | Contents
---|---
Current/ | Exact verified current or likely-current copies
Historical/ | Encountered and retained historical documents
Discovery/{run}/ | Raw A, B, C inputs and responses, dated source map, repository evidence and receipts
Review/{run}/ | Restricted unresolved evidence pending adjudication
Derived/{version}/ | Optional permitted OCR text, layout and extraction artifacts
Exports/{release}/ | Three CSV files, hashes, crosswalk under restricted access and final manifest

The first two names follow H §7. Bind actual folder IDs in configuration. Confirm Historical versus Historical Sources. Other subfolders are proposed. No automatic sharing, destructive synchronization or replacement of a verified original.

### Archive transaction across systems

1. Stream to bounded scratch, verify content type and byte limit, compute SHA-256, retain original and final URLs, fetch time, issuer and source language. Treat an HTML error page returned for a PDF as a failure.
2. Create a pending archive row keyed by project, version, digest and role. Use Country_Authority_ShortDocumentName_YearOrNoYear.pdf. Prefer a distinguishing document number before a numeric suffix. A missing year becomes NoYear in the filename.
3. Upload with an application correlation ID. On timeout search by that ID and verify the remote bytes before retrying. Store Drive file ID, parent ID, size, digest and verified time. A checksum mismatch blocks use.
4. Commit the receipt and next task together. Clean scratch after confirmation. Reconcile missing files, renamed originals, abandoned uploads and duplicate IDs daily and before release. Never silently relink to a newer text.

**Web-only case.** Record the exact verified URL, heading, time and evidence. Preserve an allowed capture with its hash for reproducibility. Use N/A in Source File when no source file was saved. Escalate restricted-copy cases without publishing sensitive content.

---
# 11   Storage and workload model

**Plan against documents, not rule counts.** The 91 distinct filename strings cannot size Drive. The following are explicit planning scenarios using decimal MB and GB. The base case assumes 150 authorized countries only for budgeting. Confirm assignments and existing Drive usage before procurement.

Scenario | Countries × files | Mean MB | Raw GB | Drive budget GB
---|---|---|---|---
Spain pilot | 1 × 40 | 8 | 0.32 | 0.55
Base | 150 × 40 | 8 | 48.00 | 82.50
Ranked universe | 195 × 40 | 8 | 62.40 | 107.25
Stress | 195 × 100 | 20 | 390.00 | 660.08

### Reproduce the estimate

Assume 30 current, 8 historical and 2 held files per base country. Allow 25% extra original versions, derived files equal to 10% of initial raw bytes and 8 MB per country for logs, responses and exports. Add 25% headroom on the subtotal.

**Base calculation** uses 6,000 files × 8 MB = 48 GB. Versions add 12 GB, derived files 4.8 GB and logs 1.2 GB. The subtotal is 66 GB, or 82.5 GB with headroom. This excludes existing storage, backups and rendered images retained at full resolution. Allow an independent protected copy of at least 60 GB for base originals and versions before backup history.

### Other resources

* **Database.** 150 × 30 current documents × 50 rows × 12 KB per row including evidence and revisions = 2.7 GB. Allow 3× for indexes, history and overhead = 8.1 GB. Start with 20 GB and alert at 70%. Count raw responses on Drive only.
* **Processing.** 4,500 current documents × 80 pages = 360,000 pages. At 15% OCR, 54,000 pages need OCR. Two slots at an assumed 3 seconds per OCR page need 22.5 hours of ideal elapsed OCR time. This excludes search, model latency and review.
* **Reforecast.** Measure file-size percentiles, unique versions, pages, OCR rate, tokens, human minutes and Drive consumption in Spain and again after five countries. The stress case is a sensitivity test, not a maximum.

---
# 12   API design

Base path **/v1**. The companion OpenAPI file defines typed requests, response envelopes and errors. These are internal application contracts. Provider integration is behind adapters.

Method and route | Principal and behavior
---|---
POST /assignments | PM creates authorized scope. Return 201 and resource ID.
POST /assignments/{id}/runs | PM or assigned researcher queues work with date, budget and prompt bundle. Return 202.
GET /runs/{id} | Read stage, revision, pending counts, spend and blocking issues.
POST /runs/{id}/commands | Pause, resume, cancel or retry an eligible job. Require expected revision.
POST /runs/{id}/repository | Submit independently collected evidence and B input, including an explicitly checked empty result.
GET /runs/{id}/items | Page through leads, versions, status reviews, rules or issues by stable cursor.
GET /items/{id} | Retrieve fields, provenance and authorized evidence references.
POST /items/{id}/decisions | Assigned reviewer records version status, correction, verification, rejection or issue disposition.
POST /runs/{id}/closeout | Submit checklist, time, chat provenance and issue summary. Server computes eligibility.
POST /runs/{id}/releases | PM freezes an eligible snapshot and queues export.
GET /releases/{id} | Poll status, row counts, authorized artifacts and hashes.

### Request semantics

Authenticate a user token and resolve roles server-side. Require Idempotency-Key on POST. Scope it by actor, operation and target. Persist canonical payload digest and original response. Same key and different payload returns 409. Check replay before expected revision. New stale mutations return 409 with current revision. Validation failures return 422. Use 429 with Retry-After for throttling.

Return trace ID on errors. Use opaque cursor pagination with a stable snapshot and ID tie-breaker. A successful 202 means accepted for processing. Poll until terminal state. Never expose provider secrets or unrestricted Drive links.

---
# 13   Workbook and output contracts

**Machine-readable field order is in contracts.json.** The kit also contains empty headers. Preserve all Unicode, quotes, embedded newlines and exact source tokens. Export UTF-8 CSV with consistent quoting and CRLF. Import as text in spreadsheet tools. Block unsafe formula-like cells from unattended spreadsheet opening and offer typed-text preview without changing evidence.

### Rule Register   /   23 fields

* **1 to 4.** Sequential positive Rule ID, grouped Provision ID, actual student initials (2 to 4 letters) and first-entry ISO date. Assign Country_ShortDocument_P01 in qualifying source order. Different provisions advance the number. One provision may have many rows.
* **5 to 12.** English country, direct jurisdiction, area, water source, exact official title, supported year, wording force and affected user as written. Nationwide area is N/A. Do not translate a title into an invented English title.
* **13 to 17.** Plain-language consequence, action, exact value and unit, trigger and periodicity. Retain modal verbs. Separate different users or conditions when they yield distinct outcomes. Keep a shared combined limit together when the text gives no individual shares.
* **18 to 23.** Verbatim original evidence, saved filename, locator including PDF viewer page or web heading, exact verified URL, translation method and review flag. Use source text or checked transcription, never an AI paraphrase.

### Search Log   /   16 fields

One row per assignment. Preserve visible model or Not shown, discovery date, prompt version and last updated share link. Record cross-check and gap completion from receipts. Round actual discovery, recovery, B and C effort to half hours. Track compute time separately. Record issue type and notes, using None when absent. Preserve multiple issues internally and select the primary issue explicitly.

### Historical Source Log   /   11 fields

One row per qualifying document, with original title, issuer, year, historical status, supported operative dates, one English sentence, file, URL and period evidence. Use year or full ISO date at supported precision, otherwise Not stated. No historical provisions. If none qualify, export headers only and retain the E no-result message separately.

---
# 14   Worked input and output

**Synthetic fixture only.** This invented instrument tests row grouping. It makes no claim about Spanish law. Do not import it into a research register.

### Input to D

A reviewer confirms an operative version, stored as Spain_Demo_ReservePlan_2026.pdf. Article 8 on viewer page 12 says the following.

> During Alert, irrigation deliveries shall fall by 20% and industrial deliveries shall fall by 10%.

No baseline is specified. Both outcomes use the same sentence. The verified URL in the fixture uses the reserved example.invalid domain.

Rule ID | Provision ID | User | Value | Condition
---|---|---|---|---
501 | Spain_ReservePlan_P01 | irrigation | 20% | During Alert
502 | Spain_ReservePlan_P01 | industrial | 10% | During Alert

### Expected reviewer behavior

Check both outcomes against the page. Preserve “shall” as mandatory wording. Retain the exact sentence in both rows. For the first description use “During Alert, irrigation deliveries must fall by 20%. Additional information needed: The baseline delivery volume to which the reduction applies.”

Missing baseline alone does not require Needs Review. If two definitions of Alert conflict, preserve the source, mark the ambiguous trigger Unclear and flag Needs Review. Use Not stated for a relevant absent value and N/A for an inapplicable concept. Do not convert 20% to 0.2 or invent a baseline.

### Counterexamples to automate

Input | Expected output
---|---
“A permit application must include a map.” | No direct allocation consequence. Reject with reason.
“Domestic supply has priority.” | Eligible nonnumeric priority. Preserve wording and use Not stated for an absent numerical value.
Expired emergency order with direct limits | E log only. Zero current rules.
Treaty assigning shares between countries | Exclude. Domestic basin distribution remains eligible.
Same PDF retrieved from two portals | One version, two retrieval records, one verified source URL per exported row.

---
# 15   Jobs, failures and publication

### Durable execution

Store job key, run, stage, input digest, attempt, state, available time, lease owner, fencing token and heartbeat. Claim due jobs with a short PostgreSQL FOR UPDATE SKIP LOCKED transaction. Commit before external work. Renew the lease during processing and require its current token on completion. Commit results and dependent jobs atomically.

Use a unique logical operation key per country campaign for A and C, and per version, profile and eligible scope for D. Save provider request IDs and raw receipts. A transport timeout with unknown provider outcome goes to reconciliation. Do not automatically pay for a second A or C. A new research campaign requires explicit authorization.

Failure | Detection and response
---|---
Transient 429 or 5xx | Honor provider wait guidance. Retry safe operations with jitter and a three-attempt cap. Escalate exhausted tasks with trace ID.
Dead source or inaccessible copy | One bounded recovery. Record important unresolved issue. Continue unrelated work.
Parser crash or missing page | Isolate failed pages. Retry safe parsing, then manual transcription or hold. Block document sign-off.
Model output invalid | Reject invalid schema. Revalidate saved response locally. Permit bounded repair only within approved budget and step policy.
Worker crash after upload | Reconcile by correlation ID and digest. Fenced commits prevent duplicate downstream work.
Quota exceeded | Reserve estimated spend before calls under a locked ledger. Pause when exhausted. Retain completed evidence.
Export interrupted | Write a private staging set. Verify hashes, headers, counts and references. Publish the manifest last. Readers ignore incomplete sets.

### Completion predicates

**In Progress** until A, independent B, C, bounded verification and dispositions are recorded. **Discovery Complete** requires a ready source set, including documented exceptions. **Collection Complete** additionally requires every eligible document accounted for, all candidate decisions, historical logging, QA checklist, issue notes and Search Log. A disclosed unresolved access issue may remain. Missing required steps cannot be waived by changing a label.

---
# 16   Nonfunctional acceptance targets

These are proposed initial acceptance tests. Measure them before promising service levels. Correctness gates apply even during outages.

ID | Target | Verification
---|---|---
N01 Integrity | 100% of released rules have eligible versions, checked source evidence and a human decision. Zero historical leaks. | Run anti-joins and evidence validators on every release.
N02 Responsiveness | p95 under 2 s for 50-row reviews and under 1 s to accept a job at 10 concurrent users and 225k rules | Timed staging test over 1,000 requests. Exclude Drive viewer and provider latency.
N03 Durability | No duplicated committed business result across retries | Kill workers before and after each external write. Replay 100 times and compare counts and hashes.
N04 Availability | 99.5% monthly internal API availability during agreed service hours | Synthetic read and enqueue probes. Track upstream failures separately.
N05 Recovery | Target DB RPO 15 min, RTO 4 h. Original-file backup RPO 24 h, restore within one business day | Continuous database recovery logs, daily protected file copies where permitted and quarterly isolated restore tests.
N06 Isolation | Zero cross-assignment data exposure | Negative access tests for API, Drive, exports and evidence links. Revoke users and retest.
N07 Cost | No new calls above reserved project and run budgets | Simulate concurrent reservations, unknown charges and exhausted shared quota.
N08 Traceability | All state changes have actor, timestamp, trace ID, reason and revision | Reconstruct any sampled released row back to source, policy and model receipts.

### Safety and operations

Keep credentials in a secret manager. Restrict Drive access to the approved project tree. Treat retrieved text as untrusted data. Prevent model-directed tool calls, validate redirect destinations, deny private-network fetches, enforce file limits and redact credentials and sensitive text from logs.

Monitor queue age, stuck leases, source failures, OCR coverage, model spend, status holds and release mismatches. Alert on missing evidence immediately and oldest ready job over 15 minutes. Pause affected releases, reconcile, restore into isolation and verify hashes before reopening. Use versioned migrations, staging smoke tests and backward-compatible rollback.

---
# 17   Pilot and release gates

### Why Spain first

P ranks Spain second and recommends it for the test drive. It exercises Spanish evidence, national and basin plans, drought conditions, groundwater, environmental flows and normative annexes. Use Júcar and Segura as starting leads while retaining national and other relevant coverage. Keep this pilot separate from existing student data.

### Evaluation design

1. Before running discovery, have a researcher independently verify an expected source list and status evidence. Hold back evaluation labels from discovery prompts. Include known exclusions and an amended or superseded version.
2. Double-check a proposed minimum of 50 outcomes across at least five current sources, including tables, nonnumeric priorities, different users and missing inputs. If fewer are available, report the denominator and expand the benchmark before claiming general performance.
3. Compare A-only recovery, incremental B finds and incremental C finds using unique verified versions. Report unresolved sources separately. A missed reference does not establish national incompleteness.
4. Match extracted outcomes by version, provision, user, trigger and consequence. Resolve reviewer disagreements before scoring. Preserve false positives and misses as regression fixtures.

Metric | Proposed pilot threshold
---|---
Discovery recall | At least 90% of the independently verified reference list recovered across A, B and C
Candidate precision and recall | At least 95% precision and 90% recall on adjudicated outcomes before human correction
Released evidence and units | 100% checked and supported. Zero unsupported values or wrong-page citations.
Historical and duplicate controls | Zero historical D jobs, duplicate IDs or unaccounted pages
Cost and effort | Report cost per verified source and minutes per accepted row. PM sets the expansion ceiling after pilot.

**Release decision.** Record sample sizes and failure examples alongside percentages. Block expansion on evidence, permission, duplicate or historical failures. After Spain, test an additional language/script and a difficult source-access country before batch deployment. Do not extrapolate global quality from Spain alone.

---
# 18   Delivery plan and decisions

Milestone | Claude Code delivers | Evidence required for acceptance
---|---|---
M0 · Contracts | Offline CSV importer, data profile, validators, synthetic fixtures and migration plan | Reproduce counts and collisions. Round-trip 23, 16 and 11 headers and multilingual evidence.
M1 · Vertical slice | FastAPI, PostgreSQL jobs, fixture Drive, one current, one historical and one unclear source, review and export | Demo source to page to row. Crash and replay. Show no historical D task and blocked unresolved status.
M2 · Integrations | Sandbox Drive, A, manual B capture, C, resolver and ledger | Demonstrate global-first order, bounded recovery, archive reconciliation and pause on budget.
M3 · Extraction | PDF, OCR, tables, D, E and reviewer screens | Show page coverage, 682 siblings, amendment holds, corrections and stable IDs.
M4 · Spain | Run approved pilot, compare independent labels, document costs and omissions | Scorecard, restore rehearsal and signed release decision before expansion.

### Decisions needed before live operation

**Sameer** confirms treatment of likely-current text, drafts, uncertain history, limited inference, custom Other values and acceptable API-run provenance in place of a shareable chat. Until then preserve evidence and hold affected final exports. Keep the required C step.

**PM and storage owner** confirm assignments, reviewer permissions, target workbook and next ID, folder IDs, historical log location, retention and reuse rights, provider access, shared token budget and backup destination. No paid run or production write is needed for M0 or M1.

### Review process

For every increment request the commit or diff, exact test commands, outputs, schema changes, rollback instructions, redacted trace and example artifact. Review correctness and research integrity first. Classify release blockers, defects and improvements separately. Reproduce reported results before accepting. The kit includes the first development brief and a repeatable handoff format.

**Start with M0.** A correct import that preserves conflicting IDs and a reproducible export gives every later model and parser a stable acceptance test.
