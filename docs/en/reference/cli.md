# CLI Commands

| Command | Purpose |
| :--- | :--- |
| `qamesh version` | Print installed QAMesh version |
| `qamesh doctor` | Check Python, config, SQLite store, and optional runtimes |
| `qamesh validate-config` | Validate `qamesh.yaml` and redact secrets |
| `qamesh engines list` | List registered engine adapters |
| `qamesh notifiers list` | List registered notifier plugins |
| `qamesh notifiers check-mappings` | Check Xray or TestRail IDs in a stored run without remote calls |
| `qamesh notifiers testrail create-run` | Create a TestRail run from explicitly mapped cases in a stored QAMesh run |
| `qamesh run` | Execute one or more engines and save events to SQLite |
| `qamesh runs list` | List recent persisted runs |
| `qamesh runs show <run_id>` | Inspect a run summary and failures |
| `qamesh runs recover` | Recover stale orphaned `running` records |
| `qamesh runs report <run_id>` | Render `text`, `markdown`, `json`, or `html` report |
| `qamesh runs trace <trace_id>` | View cross-layer W3C trace correlation report |
| `qamesh runs flakes` | Analyze chronological pass/fail/error transitions |
| `qamesh import` | Import supported CI test result files into the SQLite history |
| `qamesh runs merge` | Merge validated shard databases into one SQLite history |
| `qamesh runs prune` | Preview or remove old runs and orphaned artifacts |
| `qamesh plan risk` | Rank and select tests based on changed files |
| `qamesh report serve` | Start local/remote interactive dashboard server |
| `qamesh report export` | Export static multi-file bundle or `--single-file` HTML |
| `qamesh explore approve` | Review, approve, or apply a healing proposal |
| `qamesh mcp serve` | Start MCP server (`stdio` or `streamable-http`) |
| `qamesh plugin scaffold` | Scaffold a third-party engine or notifier plugin |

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
