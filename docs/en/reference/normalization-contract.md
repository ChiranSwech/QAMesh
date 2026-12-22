# EventSchemaV1 Normalization Contract

QAMesh normalizes results from built-in engines and importers into immutable `EventSchemaV1` records. This contract is additive and keeps `schema_version` at `1.0.0`. Framework-specific detail belongs in `metadata` or an `EvidenceRef`; the canonical status always describes the result of one test or check attempt. Optional typed `test_id` and `retry_attempt` fields preserve source identity and retry order when available.

`RunRecord.provenance` is a separately versioned optional object. It records known CI provider, commit, branch, build, shard, and retry identity. GitHub Actions, GitLab CI, and Azure Pipelines variables are detected automatically; absent values remain unknown. SQLite migration 3 adds storage for this data and for optional test IDs and retry attempts without discarding older runs.

## Canonical statuses

| `EventStatus` | Meaning | Executed pass rate | Requirements traceability |
| :--- | :--- | :--- | :--- |
| `passed` | The check completed successfully. | Counts in the numerator and denominator. | A linked requirement is verified unless another linked event failed or errored. |
| `failed` | The check ran and an assertion or expected condition failed. | Counts in the denominator only. | A linked requirement is failing. |
| `error` | The check could not complete because of an execution or infrastructure error. | Counts in the denominator only. | A linked requirement is failing. |
| `skipped` | The check did not execute. Preserve the reason in metadata when available. | Excluded from numerator and denominator. | A requirement with only skipped linked tests is `skipped`. |
| `warn` | The check completed with a non-blocking warning or an outcome that cannot honestly be called passed, failed, or skipped (for example, an expected failure/xfail). | Counts in the denominator, not the numerator. | A linked requirement is `warning` unless another linked event failed or errored. |

`executed_pass_rate = count(status == passed) / count(status != skipped)`. An empty or all-skipped set has rate `0.0` and cannot establish release readiness. A warning is executed, but it is not a pass.

## Requirements traceability

Requirements link to events through tags prefixed with `req:`, `requirement:`, `jira:`, `story:`, or `spec:`, or through string IDs in `metadata.requirements` / `metadata.requirement_ids`. A requirement is `verified` when it has at least one passing event and no failed, errored, or warning event. Failure/error takes precedence over warning, which takes precedence over pass; only-skipped links remain `skipped`. Expected requirements with no linked events are `uncovered`.

## Release decisions

| Decision | Contract |
| :--- | :--- |
| `GO` | At least one event executed; every blocking gate passed; there are no warning gates. |
| `GO_WITH_CONDITIONS` | At least one event executed; every blocking gate passed; one or more non-blocking gates warned. |
| `NO_GO` | One or more blocking gates failed. |
| `INCONCLUSIVE` | No event executed, or a mandatory blocking gate lacks evidence and no blocking gate has already failed. |

These are policy outcomes, not a rewrite of individual event statuses. The default policy requires a 100% executed pass rate, allows no failures, and treats missing required performance/accessibility/reliability evidence according to the configured policy.

## Interchange export boundaries

JUnit XML has no canonical warning status. `qamesh runs report --format junit` therefore requires an explicit `--junit-warn-as failure` or `--junit-warn-as skipped` mapping when a run contains `warn` events. The skipped mapping writes a `QAMeshWarning` marker that the QAMesh JUnit importer restores as `warn`; other JUnit consumers may display it as skipped. SARIF 2.1.0 preserves QAMesh warnings at `warning` level, failed/error events at `error` level, and omits passed/skipped events. SARIF results get a physical source location only when the event contains a safe relative source path and valid line metadata; otherwise the report retains the logical test name.

## Canonical metadata keys

Metadata remains an open JSON object for compatibility. Adapters should use these shared keys when the corresponding information exists:

| Key | Meaning and convention |
| :--- | :--- |
| `attempt` | One-based attempt number for a logical test execution. |
| `retry` | Retry count; zero or absent means the first attempt. Retry analytics uses this value when present and otherwise falls back to `attempt - 1`. |
| `nodeid` | Stable framework identity for a test, such as `path::test_name[param]`. Importers may use `classname::name`. |
| `execution_id` | Stable ID for one logical execution across attempts. |
| `invocation_id` | ID for a distinct test invocation. |
| `test_id` | Framework or source-system test identity. |
| `shard_id` | Stable CI shard/worker identity. |

Retry grouping prefers `execution_id`, `invocation_id`, `test_id`, then `nodeid`, and falls back to `test_case`. The run, engine, layer, suite, shard, and device profile continue to scope that identity.

## Original reports and attachments

Attach original reports and other files as `EvidenceRef` entries on their owning event's `evidence` list. An `EvidenceRef` carries a stable `evidence_id`, kind, path, media type, optional SHA-256, description, and metadata. The event's `event_id` and evidence ID provide the link; `metadata` can retain source-specific report names or attachment indexes. Store paths that remain valid for the owning workspace and apply the artifact access and retention policy to those files.
