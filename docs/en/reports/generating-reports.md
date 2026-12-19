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
```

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

## 4. Terminal, Markdown, and JSON

```bash
uv run qamesh runs report <run_id> --format text
uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md
uv run qamesh runs report <run_id> --format json --output summary.json
```

## Five Report Views

1. **Overview:** Release verdict, KPI strip, P95 latency, trend chart, slowest tests, failure clusters, and flakiness.
2. **Suites & Explorer:** Filterable `Layer -> Engine -> Suite -> Test Case` tree, HTTP exchanges, Copy cURL, logs, and screenshot lightbox.
3. **Trace & Timeline:** Wall-clock Gantt chart and W3C cross-layer swimlane with `MATCH` badges.
4. **Domain Insights:** Auto-shown scorecards for HTTP exchanges, device/viewport matrix, WCAG, `k6` SLA gates, AI evals, and explore healing.
5. **Run Compare:** Baseline Run A vs Target Run B diff highlighting regressions, fixes, added/removed tests, and `> +200 ms` duration deltas.
