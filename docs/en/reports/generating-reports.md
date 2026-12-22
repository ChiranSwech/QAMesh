# Generate & View Reports

Every run is stored in SQLite (`.qamesh/qamesh.db` by default) with hashed artifacts under `.qamesh/artifacts/<run_id>/<engine>/`.

## 1. Standalone Single-File HTML Report (`file://` Ready)

Produces one portable, zero-CDN `.html` file with embedded telemetry, redacted HTTP payloads, SVG charts, and base64-inlined screenshots.

```bash
# Generate right after a test run
uv run qamesh run --engine api --engine playwright --report-format html --report-out .qamesh/report.html

# Generate from any previous run
uv run qamesh runs report <run_id> --format html --output .qamesh/report.html

# Export a multi-run snapshot (last 30 runs)
uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html

# Keep complete run summaries while embedding at most 1,000 event details per run
uv run qamesh report export --single-file --limit 30 --event-limit 1000 --out .qamesh/standalone-summary.html
```

`--event-limit` applies only to single-file HTML and bounds event details per run. Run totals and
quality summaries still use the full run. The report labels truncated event details, and its
event-level filters and trace views cover the included subset. Omit the option when every event must
be available offline. Multi-file bundles continue to include complete selected run data.

## 2. Interactive Live Dashboard

```bash
# Local server
uv run qamesh report serve --port 8780

# Remote server with Host allowlist and Bearer auth
uv run qamesh report serve --host 0.0.0.0 --port 8780 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"
```

## 3. Static Multi-File Bundle

```bash
uv run qamesh report export --out .qamesh/report-bundle
```

The bundle is ready to share as a CI artifact. It includes `summary.md` for the release decision,
top issues, and suggested next actions; `index.html` for the interactive dashboard; `report.html`
for a portable standalone view; and JSON data for automated consumers. The bundle `README.md`
explains each file and reminds teams to review screenshots and traces before sharing.

## 4. Terminal, Markdown, and JSON

```bash
uv run qamesh runs report <run_id> --format text
uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md
uv run qamesh runs report <run_id> --format json --output summary.json
```

## 5. CI Interoperability Formats

Export an existing run as JUnit XML for CI test-result widgets or SARIF 2.1.0 for SARIF viewers:

```bash
uv run qamesh runs report <run_id> --format junit --output .qamesh/run.xml
uv run qamesh runs report <run_id> --format sarif --output .qamesh/run.sarif
```

You can also write either report after execution with `qamesh run --report-format junit --report-out <path>`
or `qamesh run --report-format sarif --report-out <path>`. JUnit cannot represent QAMesh's `warn`
status, so export stops when warnings are present unless you choose `--junit-warn-as failure` or
`--junit-warn-as skipped`. The selected mapping is applied to the JUnit counts and each warning's
testcase result. SARIF emits failed and
errored events at `error` level and warnings at `warning` level; passed and skipped events do not
become findings. SARIF includes a physical location only when an event has a safe relative source
path and a valid line number. Other findings retain their logical test location. QAMesh SARIF
summarizes quality test findings; code-scanning consumers may require source locations to place
findings on code.

## Five Report Views

1. **Overview:** Release verdict, KPI strip, P95 latency, trend chart, slowest tests, failure clusters, and flakiness.
2. **Suites & Explorer:** Filterable `Layer -> Engine -> Suite -> Test Case` tree, HTTP exchanges, Copy cURL, logs, and screenshot lightbox.
3. **Trace & Timeline:** Wall-clock Gantt chart and W3C cross-layer swimlane with `MATCH` badges.
4. **Domain Insights:** Auto-shown scorecards for HTTP exchanges, device/viewport matrix, WCAG, `k6` SLA gates, AI evals, and explore healing.
5. **Run Compare:** Baseline Run A vs Target Run B diff highlighting regressions, fixes, added/removed tests, and `> +200 ms` duration deltas.
