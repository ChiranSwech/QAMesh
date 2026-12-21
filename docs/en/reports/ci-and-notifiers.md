# CI/CD & Notifiers

## Exit Codes

QAMesh uses standard CI exit codes:

| Code | Meaning |
| :--- | :--- |
| `0` | Passed (`passed` / `warn` / `skipped`) |
| `1` | Test assertion or SLA threshold failure |
| `2` | Config, validation, or engine runtime error |
| `130` | Interrupted by `SIGINT` (`Ctrl+C`) or `SIGTERM` |

## Example GitHub Actions Step

```yaml
- name: Run QAMesh suite
  run: uv run qamesh run --report-format html --report-out .qamesh/report.html

- name: Upload HTML report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: qamesh-report
    path: .qamesh/report.html
```

For a team handoff, export the full report packet and upload its directory:

```yaml
- name: Export team report packet
  if: always()
  run: uv run qamesh report export --out .qamesh/report-bundle --limit 50

- name: Upload team report packet
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: qamesh-team-report
    path: .qamesh/report-bundle/
```

The packet contains a concise `summary.md`, an interactive `index.html`, a standalone `report.html`,
and machine-readable run data. Review image and trace evidence before sharing the artifact externally.

### GitLab CI

Export in `after_script` so the packet is generated after a successful or failed test step, then
retain it as a downloadable pipeline artifact:

```yaml
qamesh-tests:
  script:
    - uv run qamesh run --engine playwright
  after_script:
    - uv run qamesh report export --out .qamesh/report-bundle --limit 50
  artifacts:
    when: always
    expire_in: 30 days
    paths:
      - .qamesh/report-bundle/
```

### Azure DevOps

Publish the same packet with a pipeline artifact, including when the test step fails:

```yaml
steps:
  - script: uv run qamesh run --engine playwright
    displayName: Run QAMesh

  - script: uv run qamesh report export --out .qamesh/report-bundle --limit 50
    displayName: Export QAMesh team report
    condition: always()

  - task: PublishPipelineArtifact@1
    displayName: Publish QAMesh team report
    condition: always()
    inputs:
      targetPath: .qamesh/report-bundle
      artifact: qamesh-team-report
```

## Import Existing CI Reports

Keep your existing test runner and import its JUnit XML or .NET TRX output:

```bash
qamesh import --format junit --input "reports/**/*.xml" \
  --suite backend-ci --run-id "$CI_RUN_ID" --dry-run
qamesh import --format junit --input "reports/**/*.xml" \
  --suite backend-ci --run-id "$CI_RUN_ID"
```

The importer validates every matched file before persistence. It rejects XML DTD/entity declarations and files larger than 50 MB by default. Passing, failed, errored, skipped, and expected-failure/warning outcomes map to the canonical statuses in the [normalization contract](../reference/normalization-contract.md). Imported failures and errors return exit code `1`; malformed, unsafe, or invalid inputs return `2`. Add `--no-fail-on-test-failure` when the import step should report results without controlling the job outcome. Use `--attach-source` to retain original XML as checksummed evidence; inputs must then be inside the workspace. The source report is preserved byte-for-byte and may contain sensitive data, so protect it and apply a short retention policy.

## Parallel CI Shards and SQLite History

Each worker can upload its QAMesh SQLite database and artifact directory. A final aggregate job restores the historical database and worker outputs, merges the shards, exports a single report, posts the PR comment, then saves the updated database back to the CI cache or object storage.

```bash
qamesh runs merge --input "shards/*/.qamesh/qamesh.db" \
  --out .qamesh/merged.db --suite "release-$CI_RUN_ID"
qamesh report export --config qamesh.yaml --single-file --out .qamesh/release.html
```

Point `storage.sqlite_path` in the aggregate job's `qamesh.yaml` at `.qamesh/merged.db`. Merge validates every shard's SQLite integrity and schema before replacing the output. Events and source run IDs remain intact; evidence is relocated under `.qamesh/artifacts/<run_id>/<engine>/` and checked against SHA-256 when present. `--combined-run` also creates a deterministic umbrella `RunRecord` with `metadata.merged_from_runs`, while keeping the original shard runs.

For worker output, upload `.qamesh/qamesh.db` and `.qamesh/artifacts/` together. In the aggregate job, restore the last cached `.qamesh/merged.db` as its starting history, then merge both that database and the new worker databases into the same output path. This preserves trend history without requiring a database server.

The SQLite backend is the default and supports a light CI history workflow. Because `RunStore` is the storage boundary, a Postgres-backed plugin can be added when teams need more than roughly 10 concurrent writers or exceed about 1 million events per month.

Preview retention cleanup before applying it:

```bash
qamesh runs prune --keep-last 30 --max-age-days 30 --dry-run
qamesh runs prune --keep-last 30 --max-age-days 30 --apply
```

The preview is the default. Runs are retained when they are among the newest `--keep-last` or newer than `--max-age-days`; active `running` records are left alone. Applying the policy also removes artifact directories that no longer belong to a retained run.

## Notifiers (`qamesh.notifiers`)

Configure post-run notifications under `notifiers:` in `qamesh.yaml`. Every notifier supports `notify_on: always | on_failure | on_error`.

| Notifier | Key Options | Behavior |
| :--- | :--- | :--- |
| `slack` | `webhook_url`, `notify_on` | Posts Block Kit summary cards |
| `teams` | `webhook_url`, `notify_on` | Posts MS Teams Adaptive Cards v1.4 |
| `jira` | `project_key`, `email` + `api_token` (or `bearer_token`), `notify_on` | Creates issues deduplicated by `error_fingerprint` label |
| `github` | `token`, `notify_on` | Maintains a sticky PR summary comment |
| `github_checks` | `GITHUB_REPOSITORY`, `GITHUB_SHA`, GitHub App token | Creates a Check Run with outcome and optional source annotations |
| `xray` | `client_id`, `client_secret`, `project_key`, test mappings | Publishes final mapped results to Xray Cloud |
| `testrail` | `base_url`, `username`, `api_key`, `run_id`, case mappings | Adds final mapped results to the configured TestRail run |

Enabled notifier outcomes are saved in run metadata and shown in the team `summary.md` as `sent`,
`failed`, or `skipped_by_policy`. `sent` means the notifier call returned successfully; it does not
confirm that a person viewed the message. Notification failures remain non-blocking for the test
run, and their sanitized error details are included in the report.

## GitHub Checks quality gate

`github_checks` creates a completed Check Run for each QAMesh run. It reads repository, commit SHA,
and token values from explicit options or `GITHUB_REPOSITORY`, `GITHUB_SHA`, and `GITHUB_TOKEN`.
Check Run writes require a GitHub App installation token with the repository `Checks: write`
permission. GitHub Actions can provide its `GITHUB_TOKEN` when the workflow grants `checks: write`.

```yaml
permissions:
  contents: read
  checks: write

steps:
  - name: Run QAMesh
    run: uv run qamesh run --engine cypress
    env:
      GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
      GITHUB_REPOSITORY: ${{ github.repository }}
      GITHUB_SHA: ${{ github.sha }}
```

```yaml
notifiers:
  github_checks:
    enabled: true
    options:
      check_name: QAMesh Quality Gate
      notify_on: always
      max_annotations: 50
```

Failure and warning events become inline annotations when metadata contains a relative `file_path`
and positive `line` (or `start_line`) values. Events without source coordinates remain in the Check
Run summary. The initial request sends at most 50 annotations; the summary records any omitted
annotations. The `github` notifier continues to maintain a sticky Markdown PR comment.

Xray and TestRail require explicit test identity mappings. A JUnit `<property name="qamesh.test_id" ...>`
is preserved as `metadata.test_id`; `xray_test_key` and `testrail_case_id` properties can carry direct
remote IDs. Configured mapping dictionaries can map `test_id`, `nodeid`, or `test_case` to remote IDs.
Unmapped events fail by default; set `strict_mapping: false` only when the notifier intentionally
publishes a subset of the run. Retries are reduced to the final attempt per remote test ID, with the
retry count retained in the result comment.

Check mappings without contacting either service:

```bash
qamesh notifiers check-mappings RUN_ID --notifier testrail --config qamesh.yaml
qamesh notifiers check-mappings RUN_ID --notifier xray --config qamesh.yaml --json
```

The command reads events from the local SQLite store and exits `1` when mappings are missing,
duplicated, or invalid for TestRail. It makes no remote API calls.

Create a TestRail run explicitly from a stored QAMesh run when the mapped cases are ready:

```bash
qamesh notifiers testrail create-run \
  --qamesh-run-id QAMESH_RUN_ID --project-id 12 --suite-id 34 --config qamesh.yaml
```

Run creation includes only the mapped TestRail case IDs (`include_all: false`). The command prints
the new TestRail run ID; set `notifiers.testrail.options.run_id` to that value before publishing
results. Each invocation creates a new run, so reuse the saved `run_id` for repeat deliveries. The
existing-run notifier behavior remains the default; run creation only occurs when this explicit
command is invoked.

```yaml
notifiers:
  xray:
    enabled: true
    options:
      client_id: "<inject from CI secret store>"
      client_secret: "<inject from CI secret store>"
      project_key: STORE
      test_key_map:
        checkout::test_payment: STORE-102
  testrail:
    enabled: true
    options:
      base_url: https://example.testrail.io
      username: qa@example.com
      api_key: "<inject from CI secret store>"
      run_id: 42
      case_id_map:
        checkout::test_payment: 102
```

The secret placeholders above are documentation values; QAMesh does not expand `${...}` strings.
Have CI inject the values into a protected runtime config before invoking QAMesh. If a TestRail
instance customizes result statuses, set `status_ids` explicitly to that instance's IDs.

Xray Cloud can create a new Test Execution for each notifier call or update the configured
`test_execution_key`. Keep that key explicit when repeated CI delivery should update the same
execution.

List registered notifiers:

```bash
uv run qamesh notifiers list
```

!!! warning "Keep secrets out of git"
    Do not commit real tokens or webhook URLs to `qamesh.yaml`. QAMesh redacts common secrets from supported text, headers, structured JSON keys/values, DSNs, URL credentials/query parameters, and displayed artifact paths. This does not inspect image pixels or arbitrary application payloads, and binary Playwright trace archives may retain sensitive data. Configure `capture_screenshot: "on_failure" | "never"` and `capture_trace: "on_failure" | "never"` where supported, protect `--auth-token` and `--allowed-host` when serving reports remotely, and set short CI artifact retention.

## Redaction and evidence boundaries

| Redacted automatically | Not redacted automatically |
| :--- | :--- |
| Common secret tokens and credentials in text logs, headers, DSNs, URLs, and structured fields with sensitive JSON keys | Pixels or visible text inside binary screenshots |
| Secret-like values in free-form text that match QAMesh's supported patterns | Playwright trace ZIP contents and other opaque binary artifacts |
| Secrets in displayed evidence paths and filenames | Arbitrary free-text PII or secrets in application payloads that do not match supported patterns |

Redaction is pattern based and does not replace access controls or retention limits. Screenshots, traces, and reports can contain sensitive data. Review artifacts before sharing them outside the team.
