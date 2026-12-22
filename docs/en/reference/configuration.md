# Configuration (`qamesh.yaml`)

QAMesh automatically looks for `qamesh.yaml` or `qamesh.yml` in the current directory, or you can pass `--config path/to/qamesh.yaml`.

Unknown keys are rejected (`extra="forbid"`). Validate any config with:

```bash
uv run qamesh validate-config --config qamesh.yaml
```

## Root Schema

```yaml
version: "1"
project_name: "my-service-qa"
environment: "local"

storage:
  backend: "sqlite"
  sqlite_path: ".qamesh/qamesh.db"

execution:
  artifacts_dir: ".qamesh/artifacts"
  default_timeout_seconds: 300.0
  cancel_grace_seconds: 5.0
  fail_fast: false
  worker_isolation: "thread" # thread | process
  isolated_engines: []

logging:
  level: "INFO" # DEBUG | INFO | WARNING | ERROR
  json_format: false

mcp:
  permission_profile: "execute" # read_only | execute | author
  host: "127.0.0.1"
  port: 8765
  max_evidence_bytes: 65536
  allow_command_overrides: false
  allow_insecure_remote: false
  allowed_origins: []
  allowed_hosts: []

release_policy:
  profile: strict # strict | balanced | smoke
  by_layer: {}
  by_priority: {}
  by_suite: {}
  waivers: []

requirements_inventory: ".qamesh/requirements.json" # optional offline JSON or CSV snapshot

report_branding:
  name: "Acme Quality Report"
  subtitle: "Release 2026.12"
  logo_text: "AC"
  logo_path: "assets/acme-logo.png" # optional local PNG or JPEG, embedded into HTML
  accent_color: "#2864dc"

report_columns:
  - label: "Status"
    source: "status"
  - label: "Test case"
    source: "test_case"
  - label: "Owner"
    source: "owner"
  - label: "Build"
    source: "metadata.build_id"

engines: {}
notifiers: {}
providers: {}
```

Release policies are validated when configuration loads. `strict` remains the default. `balanced`
and `smoke` use documented threshold presets; per-layer, per-priority, and per-suite overrides can
replace pass-rate or failure ceilings. A waiver requires a reason, owner, approver, timezone-aware
creation and expiry timestamps, and a test or gate scope. Expired waivers no longer apply and appear
as report warnings.

`requirements_inventory` points to a local JSON or CSV snapshot. QAMesh never calls a ticket system
while rendering a report. JSON accepts an array of requirement objects or an object containing
`requirements`, `source`, `project`, `synced_at`, and `snapshot_version`; CSV accepts `id` (or
`external_id`/`key`), `title`, `status`, and `project` columns. Reports show inventory source,
snapshot freshness, metadata, and uncovered IDs. Without a snapshot, coverage is labelled as linked
IDs only.

The `report_branding` and `report_columns` settings apply to standalone HTML and its CSV export.
Only PNG and JPEG logo files up to 1 MB are embedded. Column sources are allowlisted event fields
or a `metadata.<key>` value; labels and values are CSV-escaped. Install the optional `qamesh[pdf]`
extra and Playwright Chromium to use `qamesh runs report RUN_ID --format pdf --output report.pdf`.
The generated PDF keeps text searchable and uses the same redacted HTML report.

```yaml
release_policy:
  profile: balanced
  by_layer:
    accessibility:
      max_failures: 0
      min_executed_pass_rate: 1.0
  waivers:
    - test_id: "playwright::web::checkout::test_submit_order"
      gate_id: max_failures
      reason: "Tracked temporary provider outage."
      issue_link: "https://issues.example/QA-42"
      owner: "checkout-team"
      approver: "qa-lead"
      created_at: "2026-06-01T09:00:00Z"
      expires_at: "2026-06-08T09:00:00Z"
```

## Environment Variable Overrides

| Variable | Overrides |
| :--- | :--- |
| `QAMESH_PROJECT` | `project_name` |
| `QAMESH_ENV` | `environment` |
| `QAMESH_DB_PATH` | `storage.sqlite_path` |
| `QAMESH_ARTIFACTS_DIR` | `execution.artifacts_dir` |
| `QAMESH_LOG_LEVEL` | `logging.level` |
| `QAMESH_APPROVAL_TOKEN` | Out-of-band healing approval token |
| `QAMESH_APPROVER` | Host-environment asserted approver name |
| `QAMESH_AXE_SCRIPT_PATH` | Custom `axe-core` script path |
