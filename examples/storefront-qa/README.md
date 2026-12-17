# QAMesh Storefront Demo Workspace

A self-contained multi-layer quality engineering showcase demonstrating QAMesh end-to-end against a real local web + REST API application ([app.py](app.py)).

## What It Demonstrates

- **API validation (`api`):** Declarative HTTPX checks (with extracted `{order_id}` chaining and `{order_id}` assertion interpolation) plus an existing `pytest` suite (`tests_api/`) using `qamesh_httpx_client`.
- **Web E2E (`playwright`):** Native Python Chromium scenarios (with in-session accessibility checks) plus an existing `pytest` suite (`tests_web/`) using `qamesh_page` and `qamesh_audit_accessibility`.
- **Accessibility & Geometry (`accessibility`):** Multi-device (`desktop_1280`, `mobile_390`) in-session WCAG + DOM bounding-box overlap/clipping/touch-target audits across `/`, `/details`, and `/checkout`.
- **Performance (`k6`):** Real Grafana `k6` load test (`k6/smoke.js`) with `--summary-export`, NDJSON time-series aggregation, W3C `traceparent` injection, and SLA gates (`http_req_duration_p95 <= 500`, `http_req_failed_rate <= 0.05`).
- **AI Evals (`evals`):** Deterministic RAG groundedness & token F1 scoring on storefront FAQ responses (zero API keys required).
- **Autonomous Exploration (`explore`):** Multi-device persona swarm exploring `/` and compiling draft `pytest` tests.
- **Cross-Layer Correlation & Dashboard:** W3C `traceparent` headers echoed across browser `fetch()`, HTTPX API calls, `pytest`, and `k6`, stored in SQLite and exported to a self-contained static dashboard bundle.

## Quickstart (One Command)

Run the entire showcase against an ephemeral demo server (`--with-k6` runs automatically if `k6` is on `PATH`):

```bash
uv run python examples/storefront-qa/run_demo.py --export-report
```

Force-enable live `k6` (fails loudly if `k6` is not installed):

```bash
uv run python examples/storefront-qa/run_demo.py --with-k6 --export-report
```

Then open the generated self-contained single-file HTML report directly in any browser (`examples/storefront-qa/.qamesh/report-bundle/report.html`), or launch the live dashboard against the recorded SQLite DB:

```bash
uv run qamesh report serve --config examples/storefront-qa/qamesh.yaml --port 8780
```

Or generate a single portable HTML report file for any run directly:

```bash
uv run qamesh report export --config examples/storefront-qa/qamesh.yaml --single-file --out storefront-report.html
```

## Interactive CLI Walkthrough

Start the storefront server in one terminal:

```bash
uv run python examples/storefront-qa/app.py --port 8090
```

In a second terminal (`cd examples/storefront-qa`):

```bash
# Validate configuration
uv run qamesh validate-config

# Run Web + API + Accessibility + Evals + Exploration (+ k6 if installed)
uv run qamesh run --engine api --engine playwright --engine accessibility --engine evals --engine explore

# Run real Grafana k6 load test explicitly
uv run qamesh run --engine k6

# Inspect cross-layer W3C traceparent requests captured by the storefront app
curl http://127.0.0.1:8090/api/trace-log

# Inspect runs, failure clusters, flakiness, and test selection
uv run qamesh runs list
uv run qamesh runs flakes
uv run qamesh plan risk --changed examples/storefront-qa/app.py

# Start the QAMesh MCP Server for Claude Code / Cursor / VS Code / Antigravity
uv run qamesh mcp serve
```

> Deliberate defect demonstration routes are also hosted at `/visual-defects` (low contrast, missing `alt`, unlabeled field, broken image, overlapping modal) and `/drifted-checkout` (`#renamed-checkout-v2` selector drift).
