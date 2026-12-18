<div align="center">

<a href="https://github.com/ChiranSwech/QAMesh">
  <img src="docs/assets/qamesh-logo.png" alt="qaMesh" width="540" />
</a>

<h3>One Unified Execution &amp; Evidence Control Plane for Web, Mobile, API, Accessibility, Performance, and AI Evaluations.</h3>

*AI-first, not AI-dependent.* Core execution, event normalization, SQLite persistence, and standalone HTML reporting run deterministically with zero AI API keys or dashboard build steps required.

[![CI](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml/badge.svg)](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue.svg)
![Version](https://img.shields.io/badge/version-0.7.0-6366f1.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)

[What is QAMesh](#what-is-qamesh) · [How It Works](#how-it-works) · [Setup](#setup) · [Writing Tests](#writing-tests) · [Mobilewright Guide](#option-c-mobilewright-mobile-testing) · [Running Tests](#running-tests) · [Generating Reports](#generating-reports) · [Understanding Reports](#understanding-reports) · [MCP & Integrations](#mcp-and-enterprise-integrations)

</div>

---

## What is QAMesh

Modern engineering teams already rely on specialized tools—Playwright for browsers, **Mobilewright (`mobilecli` / TypeScript)** for Android and iOS mobile apps, `httpx`/`pytest` for APIs, `axe-core` for WCAG accessibility, Grafana `k6` for load testing, and DeepEval/Ragas/Promptfoo for LLM evaluations. What is broken is fragmentation: test summaries, screenshots, device UI trees, HTTP logs, traces, load metrics, and eval scores sit in disconnected silos that cannot be correlated to the same request or release.

**QAMesh solves this by designing around a stable execution and evidence model rather than any single testing framework:**

- **Engine-agnostic core microkernel:** Every framework plugs in behind a strict `EngineAdapter` protocol and `pluggy` entry point (`qamesh.engines`), emitting immutable `EventSchemaV1` records (`schema_version = "1.0.0"`).
- **First-class Mobilewright integration (`mobile`):** Connects natively to `mobilecli` over a pure-Python async RFC-6455 WebSocket JSON-RPC 2.0 client (zero Node.js required) or bridges existing TypeScript Mobilewright test suites, complete with multi-device profiles and per-device `SessionLock` concurrency guards.
- **Up-front W3C distributed correlation:** Every run generates a shared 32-hex `trace_id` and per-test `span_id`, automatically propagating W3C `traceparent` headers across browser `fetch()` requests, Mobilewright sessions, HTTPX/`pytest` API calls, and `k6` load traffic.
- **Deterministic zero-API-key runtime:** Core `qamesh` runs on pure Python (`pydantic`, `pluggy`, `typer`, `pyyaml`, stdlib `sqlite3`) with automatic secret redaction (`***REDACTED***`) and zero Node/LLM SDK bloat.
- **Self-contained standalone HTML reporting:** Generates portable single-file HTML5 reports directly readable via `file://` alongside an optional React + TypeScript + Vite + ECharts live dashboard (`qamesh report serve`).
- **Native IDE AI control plane (`qamesh[mcp]`):** Exposes deterministic discovery, execution (`run_suite`, `run_mobile_suite`, `run_api_tests`, `scan_accessibility`, `run_k6_profile`, `run_llm_evals`), failure investigation, cross-layer correlation, and approval-gated test drafting over MCP (`stdio` and `streamable-http`).

### Built-in Engine & Notifier Ecosystem

| Component | Entry Point | Layer | Capabilities |
| :--- | :--- | :--- | :--- |
| **`playwright`** | `qamesh.engines` | `web` | Native YAML scenarios, `pytest` fixtures, TS bridge (`npx playwright test --reporter=json`), screenshots, traces, console/network logs, `traceparent` |
| **`mobile`** | `qamesh.engines` | `mobile` | Mobilewright dual-mode engine: pure-Python `mobilecli` WebSocket JSON-RPC client (17 native actions), TS bridge (`npx mobilewright test`), Android/iOS device matrix, UI trees, screenshots, `SessionLock` |
| **`api`** | `qamesh.engines` | `api` | Declarative HTTPX runner (variable extraction & `{var}` assertions), `pytest` fixture (`qamesh_httpx_client`), automatic W3C headers, secret redaction |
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
    CLI["qamesh CLI - Zero-AI Core"] --> Runner["ExecutionRunner and SessionLock"]
    MCP["qamesh MCP Server - IDE AI"] --> Runner
    Config["Pydantic Config and Redactor"] --> Runner

    Runner --> App["Web & Mobile: Playwright, Mobilewright, HTTPX"]
    Runner --> Qual["Quality & Load: axe-core, k6, AI Evals, Explore"]

    App --> Schema["EventSchemaV1 and Error Fingerprint"]
    Qual --> Schema
    Schema --> Store["SQLite WAL Store - qamesh.db"]
    Store --> Reports["Standalone HTML and Live Dashboard"]
    Store --> Notifiers["Slack, MS Teams, Jira, GitHub PR"]
```

### Cross-Layer W3C Trace Correlation

Instead of guessing which mobile tap or browser click triggered a backend error by timestamp alone, QAMesh allocates one 32-hex `trace_id` per run and unique 16-hex `span_id` values per test event, propagating W3C `traceparent` headers across every layer:

```mermaid
sequenceDiagram
    participant Runner as ExecutionRunner
    participant WebMob as Web and Mobilewright
    participant APIPerf as API and k6 Load
    participant App as Target App
    participant DB as SQLite Store

    Runner->>Runner: Allocate trace_id and span_id
    Runner->>WebMob: Run Playwright and Mobilewright actions
    WebMob->>App: Forward traceparent header
    App-->>WebMob: Echo traceparent and response
    Runner->>APIPerf: Run HTTPX, pytest, and k6 traffic
    APIPerf->>App: Send same trace_id
    WebMob-->>DB: Save EventSchemaV1, UI tree, PNG
    APIPerf-->>DB: Save EventSchemaV1, HTTP and k6 data
    DB-->>Runner: Unified cross-layer TraceReport
```

### Adapter Execution Lifecycle

Every engine executes inside an isolated lifecycle guarded by `finally` cleanup so screenshots, UI trees, logs, and run summaries are preserved even when tests crash:

```mermaid
flowchart LR
    S1["1. Config and Redact"] --> S2["2. Schema and SessionLock"]
    S2 --> S3["3. Execute and Teardown"]
    S3 --> S4["4. Store SQLite and Notify"]
```

---

## Setup

### Prerequisites

- **Python `>=3.11` (`3.11`–`3.14`)**
- **[`uv`](https://docs.astral.sh/uv/)** (recommended for environment management)
- Optional external runtimes only for the layers you enable:
  - **Playwright Web & Accessibility:** Chromium headless shell via `uv run playwright install --only-shell chromium` (required for `playwright`, `accessibility` in `playwright_axe` mode, and `explore`).
  - **Mobilewright (`mobile`):**
    - *Native RPC mode:* **`mobilecli`** daemon running (default `ws://127.0.0.1:9321`) connected to Android emulators/devices (`adb`) or iOS simulators (`xcrun simctl`), or set `auto_start_daemon: true`. No extra Python packages are required (`mobile` extra is pure stdlib Python).
    - *TypeScript bridge mode:* Node.js `20+` and an existing TypeScript Mobilewright project (`mobilewright.config.ts`).
  - **Performance (`k6`):** Grafana `k6` CLI on `PATH`.
  - **Optional React UI (`dashboard/`):** Node.js `20+` and `pnpm`.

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

**Lightweight core-only installation (zero browser/MCP/Node dependencies; already includes native `mobile` WebSocket RPC support):**

```bash
uv pip install .
```

**Verify your environment & installed runtimes (`playwright`, `httpx`, `pytest`, `mcp`, `mobilecli`, `k6`, `axe_core`, `pa11y`, `npx`):**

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

QAMesh supports **four authoring workflows**—declarative YAML across all layers, Python `pytest` tests with trace fixtures, native or TypeScript **Mobilewright** mobile suites, and bridges for existing external test frameworks—so teams keep existing suites while unifying reporting.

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

  mobile:
    enabled: true
    options:
      mode: "native"
      ws_url: "ws://127.0.0.1:9321"
      capture_screenshot: "always"
      capture_ui_tree: true
      device_profiles:
        - name: "pixel_android"
          platform: "android"
          device_id: "emu-5554"
          os_version: "15"
          viewport_width: 412
          viewport_height: 915
          app_id: "com.example.storefront"
        - name: "iphone_ios"
          platform: "ios"
          device_id: "sim-iphone15"
          os_version: "18.2"
          viewport_width: 393
          viewport_height: 852
          app_id: "com.example.storefront"
      scenarios:
        - name: "mobile_checkout"
          actions:
            - action: "launch_app"
              app_id: "com.example.storefront"
            - action: "fill"
              selector: "coupon_input"
              selector_type: "id"
              value: "SAVE20"
            - action: "tap"
              selector: "Add to Cart"
              selector_type: "text"
            - action: "assert_visible"
              selector: "cart_confirmed"
              selector_type: "accessibility_id"
            - action: "screenshot"
              name: "checkout_mobile"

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

### Option C: Mobilewright Mobile Testing

QAMesh's `mobile` engine (`MobilewrightEngineAdapter`) supports two seamless modes (`mode: "auto"` selects `ts_bridge` if a `mobilewright.config.*` file or TS options exist, otherwise `native`):

#### 1. Native `mobilecli` WebSocket JSON-RPC Mode (`mode: "native"`)

Communicates directly with `mobilecli` over RFC-6455 WebSocket JSON-RPC 2.0 (`device.list`, `session.start`, `action.execute`, `device.screenshot`, `device.ui_tree`, `session.end`) without requiring Node.js:

- **Device matrix & locking:** Define multiple `device_profiles` (`platform: android | ios | auto`, `device_id`, `os_version`, `model`, `viewport_width`, `viewport_height`, `locale`, `timezone`, `app_id`, `capabilities`). QAMesh acquires an exclusive `SessionLock` (`mobile:<platform>:<device_id_or_name>`) per profile and runs every matching scenario cleanly with `finally` session teardown.
- **Supported native actions (17 total):**
  - *App & deep links:* `launch_app`, `terminate_app`, `open_url`
  - *Gestures & input:* `tap`, `double_tap`, `long_press`, `fill`, `type_text`, `swipe`, `scroll`, `back`, `press_key` (`selector_type`: `auto`, `id`, `text`, `accessibility_id`, `xpath`, `bounds`; or `(x, y)` coordinates)
  - *Assertions & inspection:* `wait_for_element`, `assert_visible`, `assert_text`, `get_ui_tree`, `screenshot`
- **Automatic evidence & correlation:** Propagates `traceparent` / `tracestate` in `session.start` and `action.execute`, captures PNG screenshots and redacted accessibility hierarchy trees (`ui-tree.json`), and saves redacted `mobile-steps.json` logs.
- **Device discovery check:** Running `--engine mobile` with an empty `scenarios: []` runs `mobilecli_device_discovery`, querying `device.list` and persisting a redacted `device-inventory.json` artifact.

```yaml
engines:
  mobile:
    enabled: true
    options:
      mode: "native"
      ws_url: "ws://127.0.0.1:9321"
      auto_start_daemon: false          # Set true to spawn `mobilecli_binary` automatically
      mobilecli_binary: "mobilecli"
      capture_screenshot: "always"      # always | on_failure | never
      capture_ui_tree: true
      propagate_traceparent: true
      device_profiles:
        - name: "pixel_android"
          platform: "android"
          device_id: "emu-5554"
          os_version: "15"
          app_id: "com.example.app"
```

#### 2. Existing TypeScript Mobilewright Bridge (`mode: "ts_bridge"`)

If you already maintain Mobilewright TypeScript suites (`mobilewright.config.ts|js|mts|mjs`), QAMesh wraps `npx mobilewright test --reporter=json` (or custom `ts_command`), passes `MOBILEWRIGHT_JSON_OUTPUT_NAME`, `QAMESH_RUN_ID`, `QAMESH_TRACE_ID`, `TRACEPARENT`, and `QAMESH_TRACESTATE`, and normalizes test results, screenshots, `ACCESSIBILITY_TREE` JSON, logs, and traces into `EventSchemaV1`:

```yaml
engines:
  mobile:
    enabled: true
    options:
      mode: "ts_bridge"
      ts_project_dir: "./mobile-e2e"
      mobilewright_config: "mobilewright.config.ts"
      ts_args: ["--workers=1"]
```

### Option D: Existing TypeScript Web, `k6`, and AI Eval Suites

- **Existing Playwright TypeScript suites:** Set `playwright.options.mode: "ts_bridge"` and `ts_project_dir: "."` (runs `npx playwright test --reporter=json` and normalizes attachments and retries).
- **Grafana `k6` scripts:** Point `k6.options.profiles[].script_path` to any existing `.js` load script; QAMesh injects `TRACEPARENT` and `QAMESH_TARGET_URL`, collects `--summary-export` + NDJSON time-series data, and checks SLA gates.
- **AI Evals:** Point `evals.options.deepeval_report_path`, `ragas_report_path`, `promptfoo_config`, or `promptfoo_report_path` to existing outputs alongside deterministic cases.

---

## Running Tests

### Common CLI Workflows

```bash
# Run all enabled engines in qamesh.yaml
uv run qamesh run

# Run specific engines with a custom suite label
uv run qamesh run --engine api --engine playwright --engine mobile --suite release-gate

# Run Mobilewright targeting a specific device profile and daemon URL
uv run qamesh run --engine mobile --option mobile.ws_url=ws://127.0.0.1:9321 --option 'mobile.target_profiles=["pixel_android"]'

# Filter tests by substring and override browser options inline
uv run qamesh run --engine playwright --filter checkout --option playwright.headless=false

# Correlate runs across separate executions or processes using a shared W3C trace ID
uv run qamesh run --engine api --trace-id 11111111222222223333333344444444
uv run qamesh run --engine mobile --trace-id 11111111222222223333333344444444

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

**Exit codes** follow standard CI semantics: `0` = passed (`passed` / `warn` / `skipped`), `1` = assertion or SLA test failure, `2` = configuration, validation, or engine runtime error, `130` = interrupted by `SIGINT` (`KeyboardInterrupt`) or `SIGTERM`.

On `SIGINT` or `SIGTERM`, QAMesh triggers cooperative cancellation across active engine contexts, terminates managed subprocess groups cleanly while preserving partial events/logs, marks the run `interrupted` in SQLite, and automatically recovers stale orphaned `running` records on subsequent `runs` / `report` queries.

---

## Generating Reports

All runs persist automatically to SQLite (`.qamesh/qamesh.db` by default) and write hashed artifacts under `.qamesh/artifacts/<run_id>/<engine>/`. From that single store, QAMesh generates four complementary report outputs:

```mermaid
flowchart LR
    Store["SQLite DB and Hashed Artifacts"] --> HTML["Single-File HTML Report - offline browser ready"]
    Store --> Live["Live Dashboard - qamesh report serve"]
    Store --> Bundle["Static Bundle - qamesh report export"]
    Store --> CLI["Terminal and CI - text, markdown, json"]
```

### 1. Standalone Single-File HTML Report (`file://` Ready)

Produces one portable, zero-CDN `.html` file with embedded JSON telemetry, secret-redacted logs/HTTP payloads, SVG charts, and base64-inlined screenshots—openable directly by double-clicking in any browser or attaching to CI build artifacts:

```bash
# Generate immediately at the end of a test run
uv run qamesh run --engine api --engine playwright --engine mobile --report-format html --report-out .qamesh/report.html

# Generate from any previously stored run (includes historical trends & run diffs)
uv run qamesh runs report <run_id> --format html --output .qamesh/report.html

# Export a standalone multi-run HTML snapshot across recent history
uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html
```

### 2. Interactive Live Dashboard & Static Multi-File Bundle

```bash
# Start the local web server backed directly by SQLite + artifacts API
uv run qamesh report serve --port 8780

# Optional: restrict remote Host headers and enforce Bearer token authentication
uv run qamesh report serve --host 0.0.0.0 --port 8780 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"

# Export a directory bundle (index.html + data/*.json + artifacts/ + standalone report.html)
uv run qamesh report export --out .qamesh/report-bundle
```

> If you develop the optional React UI inside `dashboard/`, build it with `pnpm --dir dashboard install && pnpm --dir dashboard run build`. Core installations without Node.js still produce the full interactive standalone HTML report at both `report.html` and `index.html`. When `--auth-token` is enabled on `report serve`, the dashboard prompts for the Bearer token on `401` responses and surfaces SHA-256 verification status (`verified`, `INTEGRITY MISMATCH`, or `MISSING ON DISK`) consistently across both UIs.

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
  - **Layer Reliability & Latency:** Horizontal breakdown across `web`, `mobile`, `api`, `accessibility`, `performance`, `ai_eval`, `exploratory`, and `core`.
  - **Slowest Tests Leaderboard:** Ranks highest-duration events so performance regressions stand out immediately.
- **Failure Clusters (`error_fingerprint`):** Groups identical errors across tests and layers into a single deduplicated signature (matching Jira/GitHub PR deduplication keys).
- **Stability & Transition History:** Displays chronological status dot strips (green/red/amber squares), flip count, and `flake_rate` to separate genuine code regressions from intermittent flakes.

### 2. Suites & Explorer (Tree Workbench + Evidence Inspector)
- **Left Execution Tree:** Hierarchical **Layer -> Engine -> Suite -> Test Case** browser with live search (`/`), status pills, layer/engine/device/tag filters, sort modes (`Execution Order`, `Failures First`, `Slowest First`, `Alphabetical`), and keyboard navigation (`j` / `k`).
- **Right Sticky Inspector:**
  - **Metadata & Correlation:** Exact timestamps, `traceparent`, `parent_span_id`, `device_info` profile/viewport (`android`/`ios` or browser viewport), tags, and copyable `error_fingerprint`.
  - **Structured HTTP Exchanges:** Parses network artifacts into method + HTTP status pills, latency, collapsible Request/Response headers & JSON bodies, echoed `traceparent` verification badges, and one-click **Copy cURL**.
  - **Diagnostics & Evidence Gallery:** Formatted error stack traces, metrics pills, searchable/copyable JSON/text artifact viewers (`mobile-steps.json`, `ui-tree.json`, console logs) with SHA-256 checksums, Playwright trace CLI hints (`npx playwright show-trace ...`), and inline web/mobile screenshot thumbnails with a full-screen **Click-to-Zoom Lightbox** (`Prev` / `Next` / `Download`).

### 3. Trace & Timeline (Waterfall & W3C Swimlane)
- **Chronological Execution Gantt:** Visualizes concurrent and sequential execution across engines over wall-clock time.
- **W3C Cross-Layer Trace Swimlane:** Lists every span sharing the selected `trace_id`, highlighting layers traversed (`WEB -> MOBILE -> API -> PERFORMANCE`) and **`MATCH`** badges wherever the backend echoed QAMesh's injected `traceparent` header.

### 4. Domain Insights (Layer-Specific Scorecards)
Auto-activates specialized panels whenever matching layer evidence is present:
- **HTTP Exchanges:** Consolidated view of all API and browser network requests across the run.
- **Cross-Device & Viewport Matrix:** Side-by-side cards per `device_info.profile_name` (`desktop_1280` vs `mobile_390` vs `pixel_android` / `iphone_ios`) showing platform, OS version, viewport dimensions, pass/fail tallies, and inline screenshots.
- **Accessibility & DOM Geometry:** Displays WCAG scanner output (`axe-core`, `qamesh-builtin-wcag`, or `pa11y`), violation severity badges (`critical`, `serious`, `moderate`, `minor`), offending CSS selector targets (`Targets`), and DOM geometry issues (`overlap`, `clipping`, `touch_target`, `rtl`).
- **Performance & SLA Gates (`k6`):** Surfaces `avg`, `p90`, `p95`, throughput (`RPS`), error rate, check pass %, NDJSON time-series sample count, and explicit SLA threshold gate pass/fail indicators.
- **AI Evaluations (`evals`):** Framework tags, overall score progress bars against `min_score`, per-metric badges, and prompt / actual / expected output comparisons.
- **Autonomous Exploration & Healing (`explore`):** Displays visited URLs, step counts, visual defect tally, compiled draft test preview, and transparent **non-silent healing proposals** showing exact `- original_selector` / `+ proposed_selector` diffs and confidence scores without masking original failures.

### 5. Run Comparison (Baseline Diff) & Report Utilities
- Compare any **Baseline Run A** against **Target Run B** to isolate **New Regressions** (`Pass -> Fail`), **Fixes Verified** (`Fail -> Pass`), added/removed tests, and per-test duration deltas (`> +200 ms` highlighted).
- **Standalone & React Dashboard Parity:** Both views render matching KPI strips (including **P95 Latency** and status breakdown donuts), **SLA Gate** verdicts alongside `p90`/`p95`/checks telemetry in Performance, `expected_output` metrics in AI Evals, and matching `Added` / `Removed` / `> +200 ms` duration-delta comparisons.
- **Explicit Healing Approval (`explore approve`) & Target Restrictions:** Selector repair proposals (`HealingProposal`) follow a trusted two-step `pending_approval -> approved -> applied | rejected` state machine (`qamesh explore approve <proposal_file>`, then `--apply --target-file ...`), requiring interactive human confirmation or an out-of-band `--approval-token` (`QAMESH_APPROVAL_TOKEN` / `mcp.approval_token`). Healing targets are strictly restricted to existing code tests (`test_*.py`, `*_test.py`, `*.spec.*`, `*.test.*`, `tests/` modules) or QAMesh YAML scenario/action suites (`scenarios`/`actions`) located under test directories (`tests/`, `test/`, `e2e/`, `qa/`, `suites/`, `drafts/`, `generated/`), rejecting CI/deployment/app configuration manifests and symlinks while saving originals in `.qamesh/healing-backups/` and leaving historical run failures untouched.
- **Approval Trust Model & Provenance:** Approval records explicitly distinguish host assertions from independent external authentication (`approved_identity_verified=false` unless backed by an external IdP). When set, `QAMESH_APPROVER` overrides caller claims as host-environment asserted (`approved_identity_source="host_env"`, `approved_identity_assurance="host_env_asserted"`) — it assumes the process environment itself is controlled by the CI/host operator rather than acting as an independent cryptographic identity proof. Interactive local CLI confirmation prefers OS kernel/token identity facilities (POSIX `pwd.getpwuid(os.getuid())` or Win32 `GetUserNameW` over spoofable `USER`/`USERNAME` env vars, recording `os_kernel_interactive` / `host_os_session`), while shared-token caller-supplied `approver` parameters are recorded explicitly as unverified claims (`unverified:<claim>`, `approved_identity_source="caller_claimed"`, `approved_identity_assurance="caller_claimed"`).
- **Execution Timeout & Worker Isolation:** Subprocess-backed engines (`k6`, `accessibility/pa11y`, `evals/promptfoo`, `playwright/ts_bridge`, `playwright/pytest`, `api/pytest`, `mobile/ts_bridge`, `mobile` daemon startup) terminate child process trees on timeout/cancellation (`terminate_process_tree`). In-process library engines (`api` HTTPX, `mobile` native WS RPC, `playwright` native, `accessibility/playwright_axe`, `explore`, `evals` deterministic/AI SDK) default to cooperative cancellation (`execution.worker_isolation: thread`) with deferred non-concurrent teardown, `execution_unresolved=true` metadata if stopping exceeds `cancel_grace_seconds`, and `ExecutionConflictError` pre-flight protection against overlapping runs; setting `execution.worker_isolation: process` or `execution.isolated_engines` executes module-level `EngineAdapter` classes in dedicated OS child processes (`isolated_worker`) with explicit process-safe `EngineContext` contracts (JSON-serializable two-way `shared_state`, safe child AI provider reconstruction via entry points or top-level stateless classes, file-backed `SessionLockManager`, child-local cancel hooks, `0600`/`0700` POSIX and user-SID Windows ACL request files outside `artifacts_dir` cleaned on finish/spawn failure/interruption, and pre-flight `ExecutionRunnerError` rejection for incompatible capabilities).
- **Evidence Path Privacy:** Secret-bearing artifact filenames and nested directory segments (`token=...`, `api_key=...`, `Bearer ...`) are sanitized via `redact_path` before SQLite persistence and across all hydrated models, reports, bundles, and MCP payloads, while confined disk retrieval preserves artifact reads and SHA-256 verification.

---

## MCP and Enterprise Integrations

### IDE AI Assistant Setup (`qamesh[mcp]`)

Start the MCP server locally via `stdio` (for Claude Code, Cursor, VS Code, Antigravity) or over `streamable-http` for shared CI/container environments:

```bash
# Local stdio transport
uv run qamesh mcp serve
```

```bash
# Remote / shared HTTP transport with explicit Host allowlist & Bearer token auth
uv run qamesh mcp serve --transport streamable-http --host 0.0.0.0 --port 8765 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"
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

MCP tools expose deterministic execution and triage across all layers—including `run_suite`, `run_test`, `run_mobile_suite` (Mobilewright native RPC or TS bridge), `run_api_tests`, `scan_accessibility`, `run_k6_profile`, `run_llm_evals`, `explore_device`, `compare_devices`, `inspect_failure`, and `correlate_evidence`—governed by `mcp.permission_profile`, fail-closed wildcard `Host` allowlists (`--allowed-host` / `mcp.allowed_hosts`), development-only `--allow-insecure-remote`, independent Bearer authentication, optional-`Origin` non-browser client compatibility, `http(s)`/`ws(s)` URL scheme filtering, closed runtime command/env override policies (`ExecutionPolicy`), and workspace/artifacts path confinement:
- **`read_only`:** Inspection, trends, flakiness, route discovery, and failure clustering only.
- **`execute`:** Permits deterministic test/suite/mobile/a11y/k6/evals/exploration execution and non-overwriting Markdown/HTML/JSON report generation (`open_report`).
- **`author`:** Enables writing compiled test drafts to restricted test directories (`tests/`, `e2e/`, `qa/`, `.qamesh/generated/`) via `generate_test_draft` and reviewing/applying `approve_healing_proposal` when backed by an out-of-band `approval_token` matching `QAMESH_APPROVAL_TOKEN` / `mcp.approval_token`.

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
├── examples/storefront-qa/    # Runnable full-stack demo workspace + showcase script
├── dashboard/                 # Optional React + TypeScript + Vite + pnpm + ECharts UI
├── src/qamesh/
│   ├── cli/                   # Typer CLI entrypoints (`qamesh ...`)
│   ├── core/                  # Strict-typed microkernel (config, contracts, events, execution, storage, reporting)
│   ├── dashboard/             # Local HTTP server & static/single-file bundle exporter
│   ├── engines/               # Built-in adapters (playwright, mobilewright, api, accessibility, k6, evals, explore, dummy)
│   ├── mcp/                   # Official MCP server (tools, resources, prompts)
│   ├── notifiers/             # Jira, Slack, MS Teams, GitHub PR plugins
│   └── sdk/                   # Contract test harnesses & `plugin scaffold` generator
└── tests/                     # Contract, integration (incl. Playwright, Mobilewright & file:// HTML), and unit suites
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

See [CONTRIBUTING.md](CONTRIBUTING.md) for deeper contribution and architectural details.
