# QAMesh

**AI-first hybrid quality engineering platform** built around a unified, engine-agnostic execution and evidence model.

> **AI-first, not AI-dependent.** Core test execution, event normalization, SQLite persistence, and CLI reporting run deterministically with zero AI API keys or dashboard dependencies.

---

## Current Status: Phase 7 Complete (Enterprise Integrations, Analytics & Plugin SDK, `v0.7.0`)

- Versioned `EventSchemaV1` (`schema_version = "1.0.0"`) with W3C `traceparent` / `tracestate` correlation and deterministic `error_fingerprint`
- Strict `EngineAdapter`, `SessionLock`, and `NotifierPlugin` Python protocols
- `pluggy`-based plugin discovery (`qamesh.engines`, `qamesh.notifiers`) with optional-dependency isolation
- **Playwright Web Engine (`playwright`):** native Python scenarios (with optional `audit_accessibility`), `pytest` fixtures (`qamesh_page`, `qamesh_browser_context`, `qamesh_audit_accessibility`), and TypeScript suite bridge (`npx playwright test --reporter=json`) with screenshots, Playwright trace archives, console logs, and network correlation
- **HTTPX + pytest API Engine (`api`):** declarative HTTPX checks (with dot-path assertions, variable extraction, and secret redaction) plus `pytest` runner bridge with automatic W3C `traceparent` injection
- **Mobilewright Mobile Engine (`mobile`):** pure-Python async RFC-6455 WebSocket JSON-RPC client for `mobilecli` plus TypeScript Mobilewright runner bridge, multi-device profiles (`device_info`), UI tree & screenshot capture, `traceparent` correlation, and `SessionLock` device ownership
- **Accessibility Engine (`accessibility`):** in-session `axe-core` / deterministic WCAG evaluation and live DOM bounding-box geometry checks (overlap, clipping, touch target minimum size, RTL direction) across multi-device profiles, authenticated setup actions, plus optional `Pa11y` CLI bridge
- **Grafana `k6` Performance Engine (`k6`):** subprocess orchestrator with `--summary-export` + NDJSON time-series aggregation, W3C `traceparent` injection, and SLA threshold gates
- **Unified AI Evals Engine (`evals`):** canonical `EvalResult` normalizers across **DeepEval**, **Ragas**, **Promptfoo CLI**, and zero-API-key deterministic scoring (`token_f1`, `context_groundedness`, exact match)
- **Autonomous Exploration & Visual QA (`explore`):** `Explore -> Capture -> Compile -> Replay` pipeline, multi-device persona swarm (web + `mobilecli`), broken-image / occluded-control / PNG visual regression QA, draft `pytest`/YAML compilation (`PermissionProfile.AUTHOR` + explicit approval), and transparent non-silent self-healing proposals
- **Enterprise Notifier Plugins (`qamesh.notifiers`):** fingerprint-deduplicated **Jira** tickets, **Slack** Block Kit notifications, **MS Teams** Adaptive Cards v1.4, and **GitHub** sticky Pull Request comments
- **Analytics & Risk Selection (`qamesh runs flakes` / `qamesh plan risk`):** chronological flakiness classification, failure transition scoring, changed-file risk prioritization, and dashboard stability panel
- **Plugin SDK (`qamesh.sdk` / `qamesh plugin scaffold`):** reusable contract verification harnesses (`verify_engine_adapter_contract`, `verify_notifier_plugin_contract`) and external package scaffolding
- **QAMesh MCP Server (`qamesh[mcp]`):** official `mcp` Python SDK server (`stdio` and `streamable-http` transports) exposing deterministic discovery (`identify_test_gaps`, `list_notifiers`), execution (`run_suite`, `run_mobile_suite`, `scan_accessibility`, `run_k6_profile`, `run_llm_evals`, `explore_device`, `analyse_visual_accessibility`, `replay_exploration`), approved authoring (`generate_test_draft`), analytics (`analyze_flakiness`, `select_risk_tests`), failure investigation, device comparison (`compare_devices`), cross-layer correlation, trend tools, MCP resources (`qamesh://...`, `qamesh://devices`, `qamesh://coverage`, `qamesh://trends`, `qamesh://flakiness`), MCP prompts, and `read_only` / `execute` / `author` permission gates
- **Reporting & Storage:** SQLite `RunStore` with WAL mode, `qamesh runs report` (text/Markdown/JSON), failure clustering, and `qamesh runs trace <trace_id>` cross-layer correlation
- **Unified Dashboard (`qamesh report serve` / `qamesh report export`):** Optional React + TypeScript + Vite + ECharts web UI (`dashboard/`) with run timeline/waterfall, failure clusters, historical pass/flake/error trends, W3C trace inspector, redacted artifact viewer, and offline static HTML/JSON bundle export (core CLI remains Node-free)
- Deterministic `qamesh` CLI and `dummy` reference engine with reusable `EngineAdapter` contract tests

See [docs/PROPOSAL.md](docs/PROPOSAL.md) for the complete architecture, MCP strategy, and Phases 0–7 roadmap.

---

## Quickstart

Requires Python `>=3.11` and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ChiranSwech/QAMesh.git
cd QAMesh

# Install QAMesh core + Web/API/MCP extras + development tools
uv sync --all-extras --group dev

# Install Playwright headless Chromium for native Web testing
uv run playwright install --only-shell chromium

# Verify environment and plugin discovery
uv run qamesh doctor
uv run qamesh engines list

# Execute the deterministic dummy engine (and optionally write a standalone HTML report)
uv run qamesh run --engine dummy
uv run qamesh run --engine dummy --scenario mixed --report-format html --report-out .qamesh/run-report.html

# Retrieve stored runs, reports, and cross-layer traces from SQLite
uv run qamesh runs list
uv run qamesh runs show <run_id>
uv run qamesh runs report <run_id> --format markdown
uv run qamesh runs report <run_id> --format html --output .qamesh/run-report.html
uv run qamesh runs trace <trace_id>

# Start the QAMesh MCP Server for IDE AI assistants
uv run qamesh mcp serve
uv run qamesh mcp serve --transport streamable-http --port 8765

# Serve the live local Unified Dashboard or export standalone HTML / bundle reports
uv run qamesh report serve --port 8780
uv run qamesh report export --out .qamesh/report-export
uv run qamesh report export --single-file --out .qamesh/standalone-report.html

# Analyze flaky tests, compute risk-based test plans, and scaffold plugins
uv run qamesh notifiers list
uv run qamesh runs flakes --limit 30
uv run qamesh plan risk --changed src/app.py
uv run qamesh plugin scaffold my_plugin --kind both --out ./plugins
```

If you build the interactive React + ECharts dashboard UI from source (`dashboard/`):

```bash
pnpm --dir dashboard install
pnpm --dir dashboard run build
```

> Note: Building `dashboard/` requires Node.js and `pnpm` only during frontend development/CI. Core `qamesh` installation (`uv pip install .`) and CLI execution (`qamesh report serve` / `qamesh report export`) remain pure Python with zero Node dependencies.

---

## Development Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest

# Frontend dashboard checks (requires Node + pnpm)
pnpm --dir dashboard run typecheck
pnpm --dir dashboard run test
pnpm --dir dashboard run build
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on writing and verifying external `EngineAdapter` plugins.

---

## Example Storefront Workspace

See [examples/storefront-qa/README.md](examples/storefront-qa/README.md) for a runnable multi-layer demo workspace (local HTML/REST storefront app + Playwright + HTTPX/pytest + Accessibility + Grafana `k6` + Evals + Exploration + MCP + Unified Dashboard):

```bash
uv run python examples/storefront-qa/run_demo.py --export-report
```
