# QAMesh

**AI-first hybrid quality engineering platform** built around a unified, engine-agnostic execution and evidence model.

> **AI-first, not AI-dependent.** Core test execution, event normalization, SQLite persistence, and CLI reporting run deterministically with zero AI API keys or dashboard dependencies.

---

## Current Status: Phase 4 (Mobile + Accessibility, `v0.4.0`)

- Versioned `EventSchemaV1` (`schema_version = "1.0.0"`) with W3C `traceparent` / `tracestate` correlation and deterministic `error_fingerprint`
- Strict `EngineAdapter`, `SessionLock`, and `NotifierPlugin` Python protocols
- `pluggy`-based plugin discovery (`qamesh.engines`, `qamesh.notifiers`) with optional-dependency isolation
- **Playwright Web Engine (`playwright`):** native Python scenarios (with optional `audit_accessibility`), `pytest` fixtures (`qamesh_page`, `qamesh_browser_context`, `qamesh_audit_accessibility`), and TypeScript suite bridge (`npx playwright test --reporter=json`) with screenshots, Playwright trace archives, console logs, and network correlation
- **HTTPX + pytest API Engine (`api`):** declarative HTTPX checks (with dot-path assertions, variable extraction, and secret redaction) plus `pytest` runner bridge with automatic W3C `traceparent` injection
- **Mobilewright Mobile Engine (`mobile`):** pure-Python async RFC-6455 WebSocket JSON-RPC client for `mobilecli` plus TypeScript Mobilewright runner bridge, multi-device profiles (`device_info`), UI tree & screenshot capture, `traceparent` correlation, and `SessionLock` device ownership
- **Accessibility Engine (`accessibility`):** in-session `axe-core` / deterministic WCAG evaluation and live DOM bounding-box geometry checks (overlap, clipping, touch target minimum size, RTL direction) across multi-device profiles, authenticated setup actions, plus optional `Pa11y` CLI bridge
- **QAMesh MCP Server (`qamesh[mcp]`):** official `mcp` Python SDK server (`stdio` and `streamable-http` transports) exposing deterministic discovery, execution (`run_suite`, `run_mobile_suite`, `scan_accessibility`), failure investigation, device comparison (`compare_devices`), cross-layer correlation, trend tools, MCP resources (`qamesh://...`, `qamesh://devices`), MCP prompts, and `read_only` / `execute` / `author` permission gates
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

# Execute the deterministic dummy engine
uv run qamesh run --engine dummy
uv run qamesh run --engine dummy --scenario mixed

# Retrieve stored runs, reports, and cross-layer traces from SQLite
uv run qamesh runs list
uv run qamesh runs show <run_id>
uv run qamesh runs report <run_id> --format markdown
uv run qamesh runs trace <trace_id>

# Start the QAMesh MCP Server for IDE AI assistants
uv run qamesh mcp serve
uv run qamesh mcp serve --transport streamable-http --port 8765

# Serve the live local Unified Dashboard or export a self-contained static bundle
uv run qamesh report serve --port 8780
uv run qamesh report export --out .qamesh/report-export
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
