# CLI Commands

| Command | Purpose |
| :--- | :--- |
| `qamesh version` | Print installed QAMesh version |
| `qamesh doctor` | Check Python, config, SQLite store, and optional runtimes |
| `qamesh doctor --plugins` | Validate enabled plugin config and known local prerequisites without network calls |
| `qamesh doctor --connectivity` | Run opt-in read-only GET probes for supported notifier services |
| `qamesh validate-config` | Validate `qamesh.yaml` and redact secrets |
| `qamesh engines list` | List registered engine adapters |
| `qamesh notifiers list` | List registered notifier plugins |
| `qamesh notifiers check-mappings` | Check Xray or TestRail IDs in a stored run without remote calls |
| `qamesh notifiers testrail create-run` | Create a TestRail run from explicitly mapped cases in a stored QAMesh run |
| `qamesh run` | Execute one or more engines and save events to SQLite |
| `qamesh runs list` | List recent persisted runs |
| `qamesh runs show <run_id>` | Inspect a run summary and failures |
| `qamesh runs recover` | Recover stale orphaned `running` records |
| `qamesh runs report <run_id>` | Render `text`, `markdown`, `json`, `html`, `junit`, or `sarif` report |
| `qamesh runs trace <trace_id>` | View cross-layer W3C trace correlation report |
| `qamesh runs flakes` | Separate confirmed same-run retry instability from regression/fix history |
| `qamesh import` | Import supported CI test result files into the SQLite history |
| `qamesh runs merge` | Merge validated shard databases into one SQLite history |
| `qamesh runs prune` | Preview or remove old runs and orphaned artifacts |
| `qamesh plan risk` | Rank tests from optional impact mappings, name hints, and run history |
| `qamesh report serve` | Start local/remote interactive dashboard server |
| `qamesh report export` | Export a static multi-file bundle or `--single-file` HTML, with optional `--event-limit` for bounded offline detail |
| `qamesh explore approve` | Review, approve, or apply a healing proposal |
| `qamesh mcp serve` | Start MCP server (`stdio` or `streamable-http`) |
| `qamesh plugin scaffold` | Scaffold a third-party engine or notifier plugin |

`qamesh doctor --plugins --json` adds per-engine, notifier, and provider readiness details. It
checks enabled plugin configuration and known local prerequisites, identifies configured plugins
that are not registered, and never calls external services. Credentials are not echoed. Remote
connectivity remains unverified by this offline check. It checks Playwright-managed browser files
when applicable but does not launch a browser; host-installed browser channels and device endpoints
are not probed.

`qamesh doctor --connectivity --json` also enables plugin readiness checks and explicitly probes
supported notifier APIs with GET requests. It checks GitHub PR comment read access, GitHub Check Run
read access, Jira authentication, and access to the configured TestRail run. Response bodies are
discarded. A passed check confirms read access only; it does not verify write permission or that a
future notification will be delivered. Slack and Teams webhook delivery and Xray authentication are
reported as unsupported because checking them would require a message or POST request. Other
notifiers without a built-in safe probe are also reported as unsupported. Failed probes make
`doctor` exit with code 2; unsupported probes do not.

`qamesh runs report <run_id> --format junit` writes JUnit XML, and `--format sarif` writes SARIF
2.1.0. `qamesh run --report-format junit --report-out <path>` and the matching `sarif` command
can write these formats during execution. JUnit has no warning status, so a run with QAMesh `warn` events requires an explicit
`--junit-warn-as failure` or `--junit-warn-as skipped` choice. SARIF keeps failed/error events at
`error` level and QAMesh warnings at `warning` level; passing and skipped events are omitted.

`qamesh plan risk --changed src/checkout.py --impact-map qamesh-impact.yaml` accepts a local,
versioned JSON or YAML impact map. Its `risk_score` is an uncalibrated ranking value, not a
probability. The JSON output identifies whether each selection came from an explicit mapping,
coverage rule, historical outcome, or a weak name-based hint. Without provenance, stability reports
show insufficient history instead of inferring a flake from pass/fail changes across builds.

## Common `qamesh run` Flags

| Flag | Short | Purpose |
| :--- | :--- | :--- |
| `--engine` | `-e` | Engine name to run (repeatable) |
| `--suite` | `-s` | Logical suite label (default: `default`) |
| `--filter` | `-k` | Case-insensitive test name substring filter |
| `--option` | `-o` | Override engine option (`engine.key=value`, repeatable) |
| `--trace-id` | | 32-hex W3C trace ID to correlate separate runs |
| `--timeout` | | Overall timeout in seconds |
| `--report-format` | | `text` \| `markdown` \| `json` \| `html` |
| `--report-out` | | Write report directly to file |
| `--config` | `-c` | Path to `qamesh.yaml` |
| `--json` | | Emit normalized run and events as JSON |
