# QAMesh Product Remediation Roadmap

## Product goal

Make QAMesh a credible local-first and self-hostable quality platform for teams that combine
different test layers. QAMesh should keep its strengths—framework-neutral execution, cross-layer
evidence, trace correlation, and portable reports—while closing the trust, reporting, integration,
scale, and collaboration gaps that prevent teams from relying on it for release decisions.

QAMesh should compete through a coherent engineering workflow rather than a long connector list:

1. Import or run existing suites without rewriting them.
2. Preserve enough identity and provenance to explain what ran, where, and against which revision.
3. Give engineers and QA leads a clear view of changes, known issues, ownership, and coverage.
4. Let each team set a quality policy that is strict where it matters and explicit where it allows risk.
5. Support local, offline, self-hosted, and hosted use without requiring one storage vendor or AI provider.

## Market baseline

The tools below overlap with QAMesh in different ways; none is a one-to-one comparison.

| Product area | Current market bar | QAMesh response |
| :--- | :--- | :--- |
| Open-source reporting | Allure Report provides test history, retries, stability marks, filtering, quality gates, resolutions, and attachments. Its stability view distinguishes flaky, retried, fixed, regressed, and malfunctioned tests. [Allure features](https://allurereport.org/docs/features-overview/) · [stability analysis](https://allurereport.org/docs/test-stability/) | Match those trust and triage basics while joining web, API, mobile, accessibility, performance, and AI evaluation evidence in one report. |
| Self-hosted test analytics | ReportPortal combines automated results, manual test management, dashboards, integrations, access management, and failure analysis; it is Apache 2.0 licensed and self-hostable, with premium and managed offerings. [ReportPortal overview](https://reportportal.io/docs/) · [integrations](https://reportportal.io/docs/integrations/) | Finish tenant-safe ingestion, team permissions, auditable triage, and shared history without making local QAMesh depend on a hosted account. |
| Test selection | Launchable trains from past test outcomes and code changes, including extracted change characteristics; it describes its approach as more than a file-to-test name map. [Predictive Test Selection](https://help.launchableinc.com/features/predictive-test-selection/) | Begin with explicit impact mappings and optional coverage signals. Keep heuristic matches visibly labelled and do not present uncalibrated scores as probabilities. |
| Managed test management | BrowserStack Test Management combines manual and automated test management, analytics, Jira and Azure DevOps integrations, and import/export from tools such as TestRail, Zephyr Scale, Xray, and CSV. [BrowserStack Test Management](https://www.browserstack.com/docs/test-management) | Add reliable requirement inventory sync and team reporting after the local event and policy contracts are stable. |

## Delivery principles

- Preserve `EventSchemaV1` compatibility. Introduce a documented schema evolution path before adding
  required identity fields; old runs must remain readable.
- Keep raw outcomes. Flake classification, waivers, and imported results are derived or annotated
  views; they must not rewrite the original event status.
- Explain every decision. Risk candidates, gate failures, waiver use, imported status mappings, and
  requirement coverage must show the evidence behind the result.
- Treat missing history or metadata as unknown. Do not turn missing provenance into a confident
  stability or risk claim.
- Keep team policy in versioned, validated configuration. Show the effective policy in each report.
- Keep optional dependencies out of core QAMesh. Importers, PDF rendering, OIDC, database drivers,
  and hosted storage stay behind optional packages or plugins.
- Keep the local gap-audit cases and generated large datasets in the user's local-only test kit as
  requested. It is a manual acceptance suite and does not gate repository CI.

## Remediation sequence

### Stage 0 — Lock data and decision contracts

**Outcome:** every later change has a stable identity, policy, and migration contract.

Define a versioned provenance object for a run and, where required, an attempt. It should cover the
source commit, branch, CI build, provider, environment, shard, and retry attempt. Capture common CI
variables in adapters, including GitHub Actions, GitLab CI, and Azure Pipelines. Keep identity data
at run scope unless an individual attempt genuinely differs.

Define canonical test identity from an explicit test ID when available, with a fallback that
includes engine, layer, suite, test case, and parameters. Importers must preserve source IDs and
hierarchy rather than flattening them into a display string.

Define severity and ownership vocabularies and the first release-policy file format. Keep arbitrary
metadata for extensions, but make fields used for filtering and gates typed and documented.

**Acceptance:** old schema fixtures still load; new provenance survives SQLite save/load, JSON
export, report generation, and shard merge; duplicate test names with different parameters remain
distinct; missing commit identity is reported as unavailable.

### Stage 1 — Make flakiness and risk selection trustworthy

#### 1A. Separate regression movement from flaky behavior

Use run identity and revision identity when computing stability. Collapse retries into one final
outcome for cross-run trend analysis, while separately reporting within-run attempts. A pass/fail
transition across different commits is a regression or a fix, not evidence of a retry flake. A
mixed outcome for the same test and same revision is a flake candidate. Distinguish at least:

- `flaky`: outcomes vary at the same revision or within explicitly recorded attempts;
- `regressed`: passed before, failed at a newer revision;
- `fixed`: failed before, passed at a newer revision;
- `consistently_failing`: repeated failures without a passing outcome;
- `stable`: repeated consistent outcomes;
- `insufficient_history`: too little identity or history to classify.

Show the revision, attempt history, environment, and confidence basis on each insight. Never merge
tests across parameters or engine/layer/suite boundaries.

**Acceptance:** the local contract suite covers cross-commit fixes, same-commit retries, skipped and
warning outcomes, missing revisions, duplicate names, and parameterized tests. Fixed regressions do
not enter the flaky count.

#### 1B. Replace opaque “risk” claims with explainable selection modes

Add a user-maintained impact map that maps changed paths or path globs to stable test IDs, layers,
and an optional rationale. Add optional coverage input as a stronger signal. Keep name-token and
layer-hint matching as a fallback called `name-based hint`.

Expose the signal source and score components separately: explicit mapping, coverage, recent
failures, retry instability, and heuristic name overlap. Remove arbitrary 0–100 probability-like
presentation unless calibration evidence supports it. Add a full-suite fallback and report the
estimated test coverage omitted by a selected subset.

**Acceptance:** mapped tests with unrelated names are selected; accidental lexical matches are not
reported as confirmed dependencies; the CLI prints the mapping source and reason for every selected
test; selection recall is measured against a full-run corpus before being marketed as predictive.

### Stage 2 — Make reports useful to whole teams

#### 2A. Add structured ownership and product dimensions

Add typed dimensions for owner/team, priority or severity, module/component, feature, and labels.
Define stable tag normalization and matching rules. Provide combined multi-select filters for tags,
owner, priority, module, feature, layer, engine, environment, status, and revision. Support saved
views and shareable filter state in the interactive dashboard. Keep standalone HTML behavior
consistent with the live dashboard.

**Acceptance:** each filter can be combined with the others; event counts, exports, charts, and
failure lists use the same filtered set; unknown labels remain visible without breaking schema
validation.

#### 2B. Add usable quality policies and expiring waivers

Keep the existing strict policy available, but ship named `strict`, `balanced`, and `smoke` profiles
with explicit, versioned rules. Teams can override pass-rate and failure-count thresholds by layer,
priority, environment, or suite. Show the selected profile and effective thresholds in every report.

Add scoped waivers with a reason, issue link, owner/approver, creation time, expiry, and affected
test or rule. Waivers never delete failures: reports show waived and unwaived counts separately.
Expired waivers stop applying and become visible findings. Record waiver creation, renewal, and
removal in audit history.

**Acceptance:** tests prove boundary behavior at expiry, scope isolation, invalid/expired waiver
handling, policy precedence, and deterministic decisions. The gate output includes the failed test
IDs and the policy rule that evaluated them.

#### 2C. Finish client-ready report customization

Add validated theme/branding settings, logo handling, configurable table columns, column ordering,
and saved report presets. Preserve a redacted portable HTML export. Add CSV export for team analysis
and direct PDF generation through an optional renderer; browser print remains a fallback. PDF and
HTML output must use the same data filters and redact evidence consistently.

**Acceptance:** branding works in light/dark and print layouts; user-defined columns survive export;
PDF output is text-searchable and paginates without truncating long error details; optional renderer
installation does not change the core install.

### Stage 3 — Meet teams where their results already live

Extend the importer protocol before adding format-specific code. Each importer must define status
mapping, suite hierarchy, source test identity, parameters, labels, retry/attempt handling, timestamps,
and attachment path rules. Preserve raw source files as optional provenance, not as a replacement
for normalized events.

Priority order:

1. Playwright JSON as a generic import format, reusing the existing bridge normalization where
   possible.
2. Allure 2 result directories and Allure 3 result/history inputs, including retries, labels, and
   attachments.
3. Cucumber JSON with feature/scenario/step hierarchy and tags.
4. NUnit and other high-demand JUnit-compatible variants based on user evidence.

Ship a conformance corpus with valid, malformed, large, duplicate, retry, attachment, and redaction
cases for every importer. Offer optional extras or entry-point plugins for formats with dependencies.

**Acceptance:** import is deterministic and idempotent for the same file set; all count changes are
explained; a format never silently loses retry or hierarchy data; parser limits reject oversized or
unsafe input; import does not execute test code.

### Stage 4 — Make requirements coverage complete

Add a canonical requirements inventory interface. Start with local JSON/CSV so coverage works
offline, then add read-only Jira/Xray, TestRail, and Azure DevOps adapters. Store source, external
ID, title, status, project, sync time, and snapshot version. Map normalized test IDs to requirement
IDs through tags, metadata, and explicit mapping files.

Coverage reports must distinguish linked, executed, verified, failing, skipped-only, and uncovered
requirements. A report that only has tags must say that it covers linked IDs only; it must not claim
full project coverage. Show inventory freshness and source errors. Never make report generation
depend on a live ticket-system request.

**Acceptance:** an imported 100-item inventory with only a subset linked reports exact uncovered
counts; stale inventory is visibly labelled; Jira issue creation remains distinct from Jira
requirement inventory import; external IDs round-trip through export.

### Stage 5 — Scale reports and history without losing the offline path

Replace whole-run event payload loading in the live dashboard with cursor-paginated APIs and a
virtualized event table. Apply status, tag, owner, module, and text filters server-side for large
runs. Load event details and heavy evidence only when selected. Keep a bounded standalone report
mode for offline sharing and offer a documented large-report export mode.

Add SQLite migrations for test identity, test case, suite, run time, and common filter indexes.
Review query plans rather than adding indexes blindly. Rework flakiness history to read only the
fields and bounded run window it needs; add cached or incremental aggregates only after benchmarks
show they are needed.

Establish repeatable 10k, 50k, and 100k event datasets and record generation time, database size,
API p50/p95, browser first-render time, interaction latency, and peak memory on a named reference
machine. The current 10k local measurement is only a starting baseline, not a release SLO.

**Acceptance:** no unbounded browser event list is rendered; API pages have stable cursor semantics;
filters and exports match; migrations retain old data; benchmarks have explicit budgets for the
supported machine profile and publish results without changing the core install.

  **Current state:** the live run detail API now sends 100-event cursor pages, applies metadata,
  layer, engine, status, and text filters in SQLite, and limits evidence excerpts to the returned
  page. For runs with at least 10,000 events, the live view uses SQL-backed run and layer aggregates
  and labels the response as aggregate scope. Event detail remains paged. Cross-event intelligence
  cards are omitted in this fast view. Smaller runs retain the full report summary while omitting
  the duplicate span array from live responses. Flakiness history streams bounded SQLite pages
  without evidence and caps the dashboard insight payload at 200 while retaining whole-window
  counts.

  Local Windows stress runs outside the repository completed at 50,000 and 100,000 events. The
  100,000-event run measured about 13.8 seconds for insertion, 14.7 seconds for history analysis,
  36 ms for a 250-event page, 1.14 seconds for live detail assembly, and 65 KB for the returned
  100-event payload. The database was about 81 MB. The 50,000-event run measured about 7.6 seconds
  for insertion, 5.2 seconds for history analysis, 25 ms for a page, 0.52 seconds for live detail,
  and 40 MB on disk. These are local observations without a named reference machine or release
  budget. Browser first-render and peak-memory measurements remain outstanding. Single-file HTML
  now accepts `--event-limit` to bound event and trace details per run while retaining full run
  summaries and clearly labelling the included subset. In the local 10,000-event case, the full
  single-file report was about 15.6 MB. Limiting embedded detail to 100 events reduced it to about
  0.84 MB. Full single-file exports and packaged multi-file offline bundles still carry all
  selected run data, so large offline exports and reference-machine browser measurements remain
  open items for this stage.

### Stage 6 — Complete the hosted team service

Build on the existing ASGI authentication shell. Add a runnable server entry point, PostgreSQL
migrations and an `AuthRepository`, organization/project membership and audit persistence, and
tenant-bound run/event ingestion. Enforce row-level security with a runtime role that cannot bypass
it. Make uploads size-bounded, schema-validated, tenant-authorized, and idempotent; reject conflicting
replays explicitly.

After metadata ingestion is proven, add a private artifact store with digest checks, retention,
deletion, and authorization on every download. Keep evidence upload optional. Add health/readiness,
logs and metrics that omit secrets and raw evidence. Document deployment, key rotation, backup and
restore, tenant export, and incident response. Keep the local SQLite workflow fully usable without
the hosted service.

**Acceptance:** integration tests run against PostgreSQL using the production-like runtime role;
cross-tenant access fails closed; identical retries are idempotent; conflicting retries return a
conflict; deletion and restore are exercised; browser access checks membership at request time.

## Release gates for a credible alternative

Do not call the hosted product generally available until all of the following are true:

- A fixed regression is not reported as a flaky test, and retry flakes identify their revision and
  attempt evidence.
- Risk selection shows its evidence source and has measured recall against full runs.
- QA leads can filter by team-owned dimensions and understand every gate and waiver.
- Playwright, Allure, Cucumber, JUnit, and TRX results preserve useful identity and attachments.
- Requirement coverage uses a declared inventory and reports source freshness.
- 100k-event benchmark results meet published API, memory, and browser budgets.
- Hosted tenant isolation, ingestion replay, artifact privacy, backup/restore, and deletion pass
  integration checks.
- Local-only QAMesh remains useful with no account, database service, or AI key.

## Product measures

Track product quality with opt-in, privacy-safe measurements and local benchmark outputs:

- Time to import a first external suite and time to open a useful report.
- Percentage of failures correctly separated into flaky, regression, fixed, and consistently failing
  categories on a labelled benchmark set.
- Risk-selection recall at a stated test-budget percentage and rate of unsupported “direct impact”
  claims.
- Percentage of runs with provenance, structured team metadata, and mapped requirements.
- Report first render, filter latency, API p95, database growth, and peak memory at each benchmark
  size.
- Hosted upload success, idempotent replay rate, cross-tenant denial coverage, and restore success.

Do not add mandatory telemetry. Let self-hosted teams export these measurements locally.

## Recommended implementation order

Start with Stage 0 and Stage 1 because false flake and risk claims undermine every higher-level
report. Then deliver Stage 2 so teams can own and govern results. Build Stage 3 and Stage 4 against
those stable identities. Stage 5 is required before large reports or cloud launch. Complete Stage 6
only after tenant-safe persistence and upload contracts are ready.

This sequence gives QAMesh a clear path: dependable analytics first, team-ready decisions second,
ecosystem coverage third, and collaborative hosting after the data contracts have earned trust.
