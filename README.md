<div align="center">

# QAMesh

**One Unified Execution & Evidence Control Plane for Web, API, Mobile, Accessibility, Performance, and AI Evaluations.**

*AI-first, not AI-dependent.* Core execution, event normalization, SQLite persistence, and standalone HTML reporting run deterministically with zero AI API keys or dashboard build steps required.

[![CI](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml/badge.svg)](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue.svg)
![Version](https://img.shields.io/badge/version-0.7.0-6366f1.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)

[What is QAMesh](#what-is-qamesh) · [How It Works](#how-it-works) · [Setup](#setup) · [Writing Tests](#writing-tests) · [Running Tests](#running-tests) · [Generating Reports](#generating-reports) · [Understanding Reports](#understanding-reports) · [MCP & Integrations](#mcp-and-enterprise-integrations)

</div>

---

## What is QAMesh

Modern engineering teams already rely on specialized tools—Playwright for browsers, `httpx`/`pytest` for APIs, Mobilewright for native mobile, `axe-core` for WCAG accessibility, Grafana `k6` for load testing, and DeepEval/Ragas/Promptfoo for LLM evaluations. What is broken is fragmentation: test summaries, screenshots, HTTP logs, traces, load metrics, and eval scores sit in disconnected silos that cannot be correlated to the same request or release.

**QAMesh solves this by designing around a stable execution and evidence model rather than any single testing framework:**

- **Engine-agnostic core microkernel:** Every framework plugs in behind a strict `EngineAdapter` protocol and `pluggy` entry point (`qamesh.engines`), emitting immutable `EventSchemaV1` records (`schema_version = "1.0.0"`).
- **Up-front W3C distributed correlation:** Every run generates a shared 32-hex `trace_id` and per-test `span_id`, automatically propagating W3C `traceparent` headers across browser `fetch()` requests, HTTPX/pytest API calls, Mobilewright actions, and `k6` load traffic.
- **Deterministic zero-API-key runtime:** Core `qamesh` runs on pure Python (`pydantic`, `pluggy`, `typer`, `pyyaml`, stdlib `sqlite3`) with automatic secret redaction (`***REDACTED***`) and zero Node/LLM SDK bloat.
- **Self-contained standalone HTML reporting:** Generates portable single-file HTML5 reports directly readable via `file://` alongside an optional React + TypeScript + Vite + ECharts live dashboard (`qamesh report serve`).
- **Native IDE AI control plane (`qamesh[mcp]`):** Exposes deterministic discovery, execution, failure investigation, cross-layer correlation, and approval-gated test drafting over MCP (`stdio` and `streamable-http`).

### Built-in Engine & Notifier Ecosystem

| Component | Entry Point | Layer | Capabilities |
| :--- | :--- | :--- | :--- |
| **`playwright`** | `qamesh.engines` | `web` | Native YAML scenarios, `pytest` fixtures, TS bridge (`npx playwright test --reporter=json`), screenshots, traces, console/network logs, `traceparent` |
| **`api`** | `qamesh.engines` | `api` | Declarative HTTPX runner (variable extraction & `{var}` assertions), `pytest` fixture (`qamesh_httpx_client`), automatic W3C headers, secret redaction |
| **`mobile`** | `qamesh.engines` | `mobile` | Async RFC-6455 WebSocket JSON-RPC client for `mobilecli`, TS bridge, multi-device profiles, UI trees, screenshots, `SessionLock` guards |
| **`accessibility`** | `qamesh.engines` | `accessibility` | In-session `axe-core` / built-in WCAG 2.1 AA evaluator, DOM bounding-box geometry checks (`overlap`, `clipping`, `touch_target`, `rtl`), optional `Pa11y` bridge |
| **`k6`** | `qamesh.engines` | `performance` | Grafana `k6` orchestrator supporting `--summary-export`, NDJSON time-series aggregation, `TRACEPARENT` propagation, and deterministic SLA threshold gates |
| **`evals`** | `qamesh.engines` | `ai_eval` | Unified normalizers for DeepEval, Ragas, Promptfoo CLI, plus zero-API-key deterministic scoring (`token_f1`, `context_groundedness`, exact match) |
| **`explore`** | `qamesh.engines` | `exploratory` | `Explore -> Capture -> Compile -> Replay` multi-device persona swarm, Visual QA checks, draft test compiler, non-silent selector healing proposals |
| **`dummy`** | `qamesh.engines` | `core` | Deterministic reference adapter (`pass`, `fail`, `skip`, `mixed`) validating contracts and offline workflows |
| **Notifiers** | `qamesh.notifiers` | `integrations` | Fingerprint-deduplicated **Jira** tickets, **Slack** Block Kit, **MS Teams** Adaptive Cards v1.4, and **GitHub** sticky PR comments |

---

## How It Works

### Architecture Overview

```mermaid
flowchart TB
    User["QA Engineer / CI Pipeline (CLI)"]
    IDE["IDE AI Assistant (Claude Code / Cursor / VS Code / Antigravity)"]

    subgraph Entry["Control Interfaces"]
        CLI["qamesh CLI (Zero-AI Core)"]
        MCP["qamesh MCP Server (stdio & streamable-http)"]
    end

    subgraph Kernel["QAMesh Core Microkernel (Strict Pyright)"]
        Config["Pydantic v2 Config & Secret Redactor"]
        Registry["pluggy Plugin Registry (qamesh.engines / notifiers)"]
        Runner["ExecutionRunner & SessionLock"]
        Schema["EventSchemaV1 & error_fingerprint"]
        Store["RunStore -> SQLite WAL (qamesh.db)"]
        ReportEngine["Reporting, Analytics & Standalone HTML Renderer"]
    end

    subgraph Engines["Pluggable Engine Adapters"]
        Web["Playwright (Web)"]
        API["HTTPX / pytest (API)"]
        Mob["Mobilewright (Mobile)"]
        A11y["axe-core / Geometry / Pa11y"]
        Perf["Grafana k6 (Load)"]
        Eval["Evals (DeepEval / Ragas / Promptfoo)"]
        Exp["Explore & Visual QA"]
    end

    subgraph Outputs["Reports, UI & Enterprise Notifiers"]
        HTML["Standalone Single-File HTML Report (file:// ready)"]
        Dash["Unified React + Vite + ECharts Dashboard"]
        Notify["Slack / MS Teams / Jira / GitHub PR"]
    end

    User --> CLI
    IDE --> MCP
    CLI --> Runner
    MCP --> Runner
    Config --> Runner
    Registry --> Runner
    Runner --> Engines
    Engines --> Schema
    Schema --> Store
    Store --> ReportEngine
    ReportEngine --> HTML
    Store --> Dash
    Runner --> Notify
```

### Cross-Layer W3C Trace Correlation

Instead of guessing which browser click caused an API failure by timestamp alone, QAMesh generates one 32-hex `trace_id` per run and unique 16-hex `span_id` values per test event, propagating W3C `traceparent` headers everywhere:

```mermaid
sequenceDiagram
    participant Runner as ExecutionRunner
    participant Browser as Playwright (Web)
    participant API as HTTPX / pytest (API)
    participant Load as Grafana k6 (Perf)
    participant Backend as Target App Server
    participant DB as SQLite (qamesh.db)

    Runner->>Runner: Allocate run_id + trace_id (00-trace_id-span_id-01)
    Runner->>Browser: Execute web scenario with route header injection
    Browser->>Backend: GET /api/products (traceparent: 00-abc...111-01)
    Backend-->>Browser: Echo traceparent + JSON response
    Runner->>API: Execute chained HTTP checks with qamesh_httpx_client
    API->>Backend: POST /api/orders (traceparent: 00-abc...222-01)
    Runner->>Load: Execute k6 run with TRACEPARENT env & headers
    Load->>Backend: Load traffic (traceparent: 00-abc...333-01)
    Browser-->>DB: Persist EventSchemaV1 + screenshot + network JSON
    API-->>DB: Persist EventSchemaV1 + correlated_traceparents
    Load-->>DB: Persist EventSchemaV1 + percentiles + timeseries summary
    DB-->>Runner: Unified TraceReport linking Web + API + k6
```

### Adapter Execution Lifecycle

Every engine executes inside an isolated lifecycle guarded by `finally` cleanup so artifacts and run summaries are preserved even when tests crash:

```mermaid
flowchart LR
    A["1. Load qamesh.yaml & Redact Secrets"] --> B["2. validate_config() (Pydantic v2 strict)"]
    B --> C["3. Acquire SessionLock (Browser / Device)"]
    C --> D["4. adapter.setup(context)"]
    D --> E["5. adapter.execute(request, context)"]
    E --> F["6. SHA-256 Hash Evidence & Fingerprint Errors"]
    F --> G["7. adapter.teardown() in finally block"]
    G --> H["8. Persist SQLite & Dispatch Notifiers"]
```

---

## Setup

### Prerequisites

- **Python `>=3.11` (`3.11`–`3.14`)**
- **[`uv`](https://docs.astral.sh/uv/)** (recommended for environment management)
- Optional external binaries only if you enable those layers:
  - **Chromium headless shell:** installed via `uv run playwright install --only-shell chromium` (required for `playwright`, `accessibility` in `playwright_axe` mode, and `explore`)
  - **Grafana `k6`:** required only when running real `k6` load tests without `k6_command` stubs
  - **Node.js `20+` & `pnpm`:** required only if developing or rebuilding the optional `dashboard/` React UI

### 1. Install QAMesh

**Full workspace setup (all engine extras + dev checks):**

```bash
git clone https://github.com/ChiranSwech/QAMesh.git
cd QAMesh

# Sync core + web + api + mcp + mobile + accessibility + perf + evals + ai + dev
uv sync --all-extras --group dev

# Install Playwright headless Chromium for browser, accessibility & exploration
uv run playwright install --only-shell chromium
```

**Lightweight core-only installation (zero browser/MCP/Node dependencies):**

```bash
uv pip install .
```

**Verify your installation:**

```bash
uv run qamesh doctor
uv run qamesh engines list
uv run qamesh notifiers list
```

### 2. Configure a Workspace (`qamesh.yaml`)

QAMesh automatically looks for `qamesh.yaml` or `qamesh.yml` in the current working directory (or pass `--config path/to/qamesh.yaml`). Environment variables `QAMESH_PROJECT`, `QAMESH_ENV`, `QAMESH_DB_PATH`, `QAMESH_ARTIFACTS_DIR`, and `QAMESH_LOG_LEVEL` override YAML settings cleanly.

Create `qamesh.yaml` in your project root:

```yaml
version: "1"
project_name: "my-service-qa"
environment: "local"

storage:
  sqlite_path: ".qamesh/qamesh.db"

execution:
  artifacts_dir: ".qamesh/artifacts"
  default_timeout_seconds: 120.0
  fail_fast: false

mcp:
  permission_profile: "execute" # read_only | execute | author
  host: "127.0.0.1"
  port: 8765
```

Validate your config (secrets in tokens, passwords, webhooks, and `Bearer` headers are automatically redacted before printing or saving):

```bash
uv run qamesh validate-config --config qamesh.yaml
```

### 3. Try the Included Full-Stack Demo in 10 Seconds

QAMesh includes a complete, runnable demo app in [examples/storefront-qa/](examples/storefront-qa/README.md) with an HTTP storefront UI + REST API, `playwright`, `api`, `accessibility`, `k6`, `evals`, `explore`, and `pytest` suites:

```bash
uv run python examples/storefront-qa/run_demo.py --export-report
```

Open `examples/storefront-qa/.qamesh/report-bundle/report.html` directly in any browser to inspect a multi-layer report with inline screenshots, HTTP exchanges, trace swimlanes, and metrics.

---

## Writing Tests

QAMesh supports **three authoring styles**—declarative YAML, Python `pytest` tests with first-class QAMesh fixtures, and adapters wrapping existing external suites—so teams can keep existing tests while unifying reporting.

### Option A: Declarative Multi-Layer Tests in `qamesh.yaml`

Add any combination of engines directly inside `engines:` in `qamesh.yaml`:

```yaml
engines:
  api:
    enabled: true
    options:
      mode: "httpx"
      base_url: "http://127.0.0.1:8090"
      requests:
        - name: "create_order"
          method: "POST"
          url: "/api/orders"
          json:
            item_id: "sku-router-1"
            qty: 1
            coupon: "SAVE20"
          expected_status: 201
          extract:
            order_id: "order_id"
        - name: "fetch_order"
          method: "GET"
          url: "/api/orders/{order_id}"
          expected_status: 200
          expected_json_paths:
            order_id: "{order_id}"
            status: "confirmed"

  playwright:
    enabled: true
    options:
      mode: "native"
      browser: "chromium"
      headless: true
      base_url: "http://127.0.0.1:8090"
      capture_screenshot: "always"
      capture_trace: "always"
      scenarios:
        - name: "checkout_flow"
          audit_accessibility: true
          actions:
            - action: "goto"
              url: "/"
            - action: "fill"
              selector: "#coupon-input"
              value: "SAVE20"
            - action: "click"
              selector: "#add-cart-btn"
            - action: "assert_text"
              selector: "#cart-status"
              text: "confirmed ($119.2)"
            - action: "assert_no_console_errors"

  accessibility:
    enabled: true
    options:
      mode: "playwright_axe"
      base_url: "http://127.0.0.1:8090"
      device_profiles:
        - name: "desktop_1280"
          viewport_width: 1280
          viewport_height: 720
        - name: "mobile_390"
          viewport_width: 390
          viewport_height: 844
          is_mobile: true
          has_touch: true
          min_touch_target_px: 44
      targets:
        - name: "home"
          url: "/"

  k6:
    enabled: true
    options:
      base_url: "http://127.0.0.1:8090"
      profiles:
        - name: "smoke_load"
          script_path: "k6/smoke.js"
          vus: 5
          duration: "5s"
          thresholds:
            - metric: "http_req_duration_p95"
              op: "lte"
              target: 300.0
            - metric: "http_req_failed_rate"
              op: "lte"
              target: 0.01

  evals:
    enabled: true
    options:
      mode: "deterministic"
      pass_threshold: 0.75
      cases:
        - name: "warranty_rag_answer"
          prompt: "What warranty covers Mesh Router Pro?"
          actual_output: "Includes a 3-year hardware warranty and 30-day returns."
          expected_output: "Includes a 3-year hardware warranty and 30-day returns."
          retrieval_context:
            - "All Mesh Router Pro orders include a 3-year hardware warranty and 30-day return window."
```

### Option B: Python `pytest` Suites with QAMesh Trace Fixtures

When QAMesh runs `api` or `playwright` in `mode: "pytest"`, it automatically loads `qamesh.engines.pytest_plugin`, injecting correlated `traceparent` headers and capturing screenshots, traces, and redacted HTTP payloads for every test function.

**API test (`tests_api/test_orders.py`):**

```python
from typing import Any


def test_order_lifecycle(qamesh_httpx_client: Any) -> None:
    created = qamesh_httpx_client.post(
        "/api/orders",
        json={"item_id": "sku-router-1", "qty": 1, "coupon": "SAVE20"},
    )
    assert created.status_code == 201
    order_id = created.json()["order_id"]

    fetched = qamesh_httpx_client.get(f"/api/orders/{order_id}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "confirmed"
```

**Web + In-Session Accessibility test (`tests_web/test_checkout.py`):**

```python
from typing import Any
from playwright.sync_api import expect


def test_checkout_and_wcag(qamesh_page: Any, qamesh_audit_accessibility: Any) -> None:
    qamesh_page.goto("/", wait_until="networkidle")
    qamesh_page.fill("#coupon-input", "SAVE20")
    qamesh_page.click("#add-cart-btn")
    expect(qamesh_page.locator("#cart-status")).to_contain_text("confirmed ($119.2)")

    # Audits WCAG rules + overlap/clipping/touch-target geometry in the live session
    report = qamesh_audit_accessibility(qamesh_page, assert_clean=True)
    assert report["counts"]["violations"] == 0
```

Available built-in `pytest` fixtures include `qamesh_base_url`, `qamesh_httpx_client`, `qamesh_page`, `qamesh_browser_context`, `qamesh_audit_accessibility`, `qamesh_run_id`, `qamesh_trace_id`, `qamesh_span_id`, `qamesh_traceparent`, `qamesh_trace_headers`, and `qamesh_artifacts_dir`.

Run existing `pytest` folders via `qamesh.yaml`:

```yaml
engines:
  api:
    enabled: true
    options:
      mode: "pytest"
      base_url: "http://127.0.0.1:8090"
      pytest_paths: ["tests_api"]
  playwright:
    enabled: true
    options:
      mode: "pytest"
      base_url: "http://127.0.0.1:8090"
      pytest_paths: ["tests_web"]
```

### Option C: Existing TypeScript, Mobile, `k6`, and Eval Suites

- **Existing Playwright TypeScript suites:** Set `playwright.options.mode: "ts_bridge"` and `ts_project_dir: "."` (runs `npx playwright test --reporter=json` and normalizes attachments and retries).
- **Mobilewright (`mobilecli`):** Set `mobile.options.mode: "native"` with `ws_url` pointing to `mobilecli` JSON-RPC (`tap`, `fill`, `swipe`, `open_url`, `assert_visible`), or `mode: "ts_bridge"` for existing TypeScript Mobilewright suites.
- **Grafana `k6` scripts:** Point `k6.options.profiles[].script_path` to any existing `.js` load script; QAMesh injects `TRACEPARENT` and `QAMESH_TARGET_URL`, collects `--summary-export` + NDJSON time-series data, and checks SLA gates.
- **AI Evals:** Point `evals.options.deepeval_report_path`, `ragas_report_path`, `promptfoo_config`, or `promptfoo_report_path` to existing outputs alongside deterministic cases.

---

## Running Tests

### Common CLI Workflows

```bash
# Run all enabled engines in qamesh.yaml
uv run qamesh run

# Run specific engines with a custom suite label
uv run qamesh run --engine api --engine playwright --suite release-gate

# Filter tests by substring and override engine options inline
uv run qamesh run --engine playwright --filter checkout --option playwright.headless=false

# Correlate runs across separate executions or processes using a shared W3C trace ID
uv run qamesh run --engine api --trace-id 11111111222222223333333344444444
uv run qamesh run --engine playwright --trace-id 11111111222222223333333344444444

# Inspect recent runs, failure details, and cross-layer traces
uv run qamesh runs list
uv run qamesh runs show <run_id>
uv run qamesh runs trace <trace_id>
```

### Smart Selection & Flakiness Commands

```bash
# Analyze chronological pass/fail/error transitions across the last N runs
uv run qamesh runs flakes --limit 30

# Rank and select only tests relevant to changed files and historical risk
uv run qamesh plan risk --changed src/checkout.py --changed examples/storefront-qa/app.py
```

**Exit codes** follow standard CI semantics: `0` = passed (`passed` / `skipped`), `1` = assertion or SLA test failure, `2` = configuration, validation, or engine runtime error.

---

## Generating Reports

All runs persist automatically to SQLite (`.qamesh/qamesh.db` by default) and write hashed artifacts under `.qamesh/artifacts/<run_id>/<engine>/`. From that single store, QAMesh generates four complementary report outputs:

```mermaid
flowchart LR
    Store["SQLite (qamesh.db) + Artifacts"] --> SingleHTML["Single-File HTML Report (--report-format html / --single-file)"]
    Store --> LiveDash["Live Web Observatory (qamesh report serve --port 8780)"]
    Store --> Bundle["Static Directory Bundle (qamesh report export --out dir)"]
    Store --> TextCLI["CLI / CI Output (text | markdown | json)"]
```

### 1. Standalone Single-File HTML Report (`file://` Ready)

Produces one portable, zero-CDN `.html` file with embedded JSON telemetry, secret-redacted logs/HTTP payloads, SVG charts, and base64-inlined screenshots—openable directly by double-clicking in any browser or attaching to CI build artifacts:

```bash
# Generate immediately at the end of a test run
uv run qamesh run --engine api --engine playwright --report-format html --report-out .qamesh/report.html

# Generate from any previously stored run (includes historical trends & run diffs)
uv run qamesh runs report <run_id> --format html --output .qamesh/report.html

# Export a standalone multi-run HTML snapshot across recent history
uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html
```

### 2. Interactive Live Dashboard & Static Multi-File Bundle

```bash
# Start the local web server backed directly by SQLite + artifacts API
uv run qamesh report serve --port 8780

# Export a directory bundle (index.html + data/*.json + artifacts/ + standalone report.html)
uv run qamesh report export --out .qamesh/report-bundle
```

> If you develop the optional React UI inside `dashboard/`, build it with `pnpm --dir dashboard install && pnpm --dir dashboard run build`. Core installations without Node.js still produce the full interactive standalone HTML report at both `report.html` and `index.html`.

### 3. Terminal, Markdown, and JSON Reports

```bash
uv run qamesh runs report <run_id> --format text
uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md
uv run qamesh runs report <run_id> --format json --output summary.json
```

---

## Understanding Reports

Both the standalone HTML report (`report.html`) and Unified Dashboard organize telemetry into five focused views so you can move from executive release verdict to exact root cause in seconds:

### 1. Overview (Release Health & Bottlenecks)
- **KPI Strip:** Shows active run verdict (`PASSED` / `FAILED` / `ERROR`), pass/fail/error/skip split bar, historical pass rate across stored runs, **P95 / average / peak latency**, active quality layers, failure cluster count, and flaky test tally.
- **Interactive SVG Charts:**
  - **Execution Breakdown Donut:** Click any status segment (`passed`, `failed`, `error`, `skipped`) to jump directly into the filtered test explorer.
  - **Historical Run Trend:** Stacked bar chart of events per run overlaid with pass-rate trendline; click any bar to switch the active run across the entire report.
  - **Layer Reliability & Latency:** Horizontal breakdown across `web`, `api`, `mobile`, `accessibility`, `performance`, `ai_eval`, `exploratory`, and `core`.
  - **Slowest Tests Leaderboard:** Ranks highest-duration events so performance regressions stand out immediately.
- **Failure Clusters (`error_fingerprint`):** Groups identical errors across tests and layers into a single deduplicated signature (matching Jira/GitHub PR deduplication keys).
- **Stability & Transition History:** Displays chronological status dot strips (green/red/amber squares), flip count, and `flake_rate` to separate genuine code regressions from intermittent flakes.

### 2. Suites & Explorer (Tree Workbench + Evidence Inspector)
- **Left Execution Tree:** Hierarchical **Layer -> Engine -> Suite -> Test Case** browser with live search (`/`), status pills, layer/engine/device/tag filters, sort modes (`Execution Order`, `Failures First`, `Slowest First`, `Alphabetical`), and keyboard navigation (`j` / `k`).
- **Right Sticky Inspector:**
  - **Metadata & Correlation:** Exact timestamps, `traceparent`, `parent_span_id`, `device_info` profile/viewport, tags, and copyable `error_fingerprint`.
  - **Structured HTTP Exchanges:** Parses network artifacts into method + HTTP status pills, latency, collapsible Request/Response headers & JSON bodies, echoed `traceparent` verification badges, and one-click **Copy cURL**.
  - **Diagnostics & Evidence Gallery:** Formatted error stack traces, metrics pills, searchable/copyable JSON/text artifact viewers with SHA-256 checksums, Playwright trace CLI hints (`npx playwright show-trace ...`), and inline screenshot thumbnails with a full-screen **Click-to-Zoom Lightbox** (`Prev` / `Next` / `Download`).

### 3. Trace & Timeline (Waterfall & W3C Swimlane)
- **Chronological Execution Gantt:** Visualizes concurrent and sequential execution across engines over wall-clock time.
- **W3C Cross-Layer Trace Swimlane:** Lists every span sharing the selected `trace_id`, highlighting layers traversed (`WEB -> API -> PERFORMANCE`) and **`MATCH`** badges wherever the backend server echoed QAMesh's injected `traceparent` header.

### 4. Domain Insights (Layer-Specific Scorecards)
Auto-activates specialized panels whenever matching layer evidence is present:
- **HTTP Exchanges:** Consolidated view of all API and browser network requests across the run.
- **Cross-Device & Viewport Matrix:** Side-by-side cards per `device_info.profile_name` (`desktop_1280` vs `mobile_390` vs `android`/`ios`) showing viewport dimensions, pass/fail tallies, and inline screenshots.
- **Accessibility & DOM Geometry:** Displays WCAG scanner output (`axe-core`, `qamesh-builtin-wcag`, or `pa11y`), violation severity badges (`critical`, `serious`, `moderate`, `minor`), offending CSS selector targets (`Targets`), and DOM geometry issues (`overlap`, `clipping`, `touch_target`, `rtl`).
- **Performance & SLA Gates (`k6`):** Surfaces `avg`, `p90`, `p95`, throughput (`RPS`), error rate, check pass %, NDJSON time-series sample count, and explicit SLA threshold gate pass/fail indicators.
- **AI Evaluations (`evals`):** Framework tags, overall score progress bars against `min_score`, per-metric badges, and prompt / actual / expected output comparisons.
- **Autonomous Exploration & Healing (`explore`):** Displays visited URLs, step counts, visual defect tally, compiled draft test preview, and transparent **non-silent healing proposals** showing exact `- original_selector` / `+ proposed_selector` diffs and confidence scores without masking original failures.

### 5. Run Comparison (Baseline Diff) & Report Utilities
- Compare any **Baseline Run A** against **Target Run B** to isolate **New Regressions** (`Pass -> Fail`), **Fixes Verified** (`Fail -> Pass`), added/removed tests, and per-test duration deltas (`> +200 ms` highlighted).
- Includes **Dark / Light theme switching** (`t`), **Print / Save PDF** (`@media print` executive layout), redacted JSON export, and `?` keyboard shortcuts help.

---

## MCP and Enterprise Integrations

### IDE AI Assistant Setup (`qamesh[mcp]`)

Start the MCP server locally via `stdio` (for Claude Code, Cursor, VS Code, Antigravity) or over `streamable-http` for shared CI/container environments:

```bash
# Local stdio transport
uv run qamesh mcp serve

# Remote / shared HTTP transport
uv run qamesh mcp serve --transport streamable-http --host 127.0.0.1 --port 8765
```

Example `.mcp.json` / client entry:

```json
{
  "mcpServers": {
    "qamesh": {
      "command": "uv",
      "args": ["run", "qamesh", "mcp", "serve", "--config", "qamesh.yaml"]
    }
  }
}
```

Permission governance is enforced via `mcp.permission_profile`:
- **`read_only`:** Inspection, trends, flakiness, route discovery, and failure clustering only.
- **`execute`:** Permits deterministic test/suite/a11y/k6/evals/exploration execution.
- **`author`:** Enables writing compiled test drafts to disk via `generate_test_draft` when `approved=True` is explicitly passed.

### Enterprise Notifiers (`qamesh.notifiers`)

Configure post-run notifications in `qamesh.yaml` (`notifiers:`): **Slack** (Block Kit), **MS Teams** (Adaptive Cards v1.4), **Jira** (auto-deduplicated by `error_fingerprint` label), and **GitHub** (sticky PR summary comments), controlled via `notify_on: always | on_failure | on_error`.

### Extending QAMesh with Custom Plugins (`qamesh.sdk`)

Scaffold a standalone third-party engine or notifier package and validate it against QAMesh's contract harnesses:

```bash
uv run qamesh plugin scaffold my_probe --kind both --out ./plugins
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the `EngineAdapter` and `NotifierPlugin` contract checklist.

---

## Repository Layout & Development Checks

```text
├── .github/workflows/ci.yml   # Linux & Windows matrix (Python 3.11, 3.13 + clean core smoke test)
├── docs/PROPOSAL.md           # Architecture, design principles & Phases 0-7 roadmap
├── examples/storefront-qa/    # Runnable full-stack demo workspace + showcase script
├── dashboard/                 # Optional React + TypeScript + Vite + pnpm + ECharts UI
├── src/qamesh/
│   ├── cli/                   # Typer CLI entrypoints (`qamesh ...`)
│   ├── core/                  # Strict-typed microkernel (config, contracts, events, execution, storage, reporting)
│   ├── dashboard/             # Local HTTP server & static/single-file bundle exporter
│   ├── engines/               # Built-in adapters (playwright, api, mobilewright, accessibility, k6, evals, explore, dummy)
│   ├── mcp/                   # Official MCP server (tools, resources, prompts)
│   ├── notifiers/             # Jira, Slack, MS Teams, GitHub PR plugins
│   └── sdk/                   # Contract test harnesses & `plugin scaffold` generator
└── tests/                     # Contract, integration (incl. Playwright & file:// HTML), and unit suites
```

Run all repository quality gates:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest

# Optional frontend UI checks (requires Node.js + pnpm)
pnpm --dir dashboard run typecheck
pnpm --dir dashboard run test
pnpm --dir dashboard run build
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/PROPOSAL.md](docs/PROPOSAL.md) for deeper contribution and architectural details.
