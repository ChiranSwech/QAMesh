<div align="center">

<a href="https://github.com/ChiranSwech/QAMesh">
  <img src="docs/assets/qamesh-logo.png" alt="qaMesh" width="540" />
</a>

<h3>One Unified Execution &amp; Evidence Control Plane for Web, Mobile, API, Accessibility, Performance, and AI Evaluations.</h3>

*AI-first, not AI-dependent.* Deterministic execution, W3C trace correlation, SQLite persistence, and portable single-file HTML reports—with **zero mandatory AI API keys** or Node.js build steps.

[![CI](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml/badge.svg)](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue.svg)
![Version](https://img.shields.io/badge/version-0.7.0-6366f1.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)

[**Documentation (EN)**](docs/en/index.md) · [**Quickstart**](docs/en/getting-started/existing-project.md) · [**Test Guides**](docs/en/guides/web-playwright.md) · [**Reports & CI**](docs/en/reports/generating-reports.md) · [**FAQ**](docs/en/faq.md)

</div>

---

## Why QAMesh

Modern QA teams juggle fragmented tools—Playwright for browsers, Mobilewright for Android and iOS, `httpx`/`pytest` for APIs, `axe-core` for WCAG, Grafana `k6` for load, and DeepEval/Ragas/Promptfoo for AI evals. Results, screenshots, traces, and metrics live in disconnected silos.

**QAMesh unifies every layer behind one stable execution and evidence model:**

- **Engine-agnostic microkernel:** Every framework plugs in behind an `EngineAdapter` protocol and `pluggy` entry point, emitting immutable `EventSchemaV1` records.
- **Test apps in any language:** Core runs on Python 3.11+, while testing Java, C#, Node.js, Go, PHP, Ruby, Python, Android, or iOS apps—using YAML, `pytest`, TypeScript Playwright, TypeScript Mobilewright, or `k6` JS.
- **Cross-layer W3C trace correlation:** One `trace_id` links browser clicks, mobile taps, API calls, and `k6` load traffic end to end via `traceparent`.
- **Self-contained offline HTML reports:** Generate a single `file://`-ready HTML5 report with embedded charts, redacted HTTP exchanges, trace swimlanes, and base64 screenshots—plus an optional live React dashboard.
- **Built-in enterprise security:** Automatic secret redaction (`***REDACTED***`), fail-closed Host/Origin controls, approval-gated self-healing, and per-device `SessionLock` guards.
- **IDE AI ready (`qamesh[mcp]`):** Native MCP server exposing deterministic execution, failure clustering, and evidence correlation over `stdio` or `streamable-http`.

## Architecture at a Glance

```mermaid
flowchart TB
    CLI["qamesh CLI (Zero-AI Core)"] --> Runner["ExecutionRunner & SessionLock"]
    MCP["qamesh MCP Server (IDE AI)"] --> Runner
    Runner --> Layers["Web · Mobile · API · Accessibility · k6 · AI Evals · Explore"]
    Layers --> Schema["EventSchemaV1 & Error Fingerprint"]
    Schema --> Store["SQLite WAL Store (qamesh.db)"]
    Store --> Reports["Standalone HTML · Live Dashboard · Markdown/JSON"]
    Store --> Notifiers["Slack · MS Teams · Jira · GitHub PR"]
```

## Built-in Ecosystem

| Component | Layer | Capabilities |
| :--- | :--- | :--- |
| **`playwright`** | `web` | YAML scenarios, `pytest` fixtures, TS bridge, screenshots, traces, `traceparent` |
| **`mobile`** | `mobile` | Mobilewright dual-mode: pure-Python `mobilecli` WS RPC (17 actions) & TS bridge for Android/iOS |
| **`api`** | `api` | Declarative HTTPX chains (`{var}` extract/assert), `pytest` fixture, W3C headers, secret redaction |
| **`accessibility`** | `accessibility` | `axe-core` / built-in WCAG 2.1 AA, DOM geometry checks (`overlap`, `clipping`, `touch_target`, `rtl`) |
| **`k6`** | `performance` | Grafana `k6` runner, NDJSON time-series, `TRACEPARENT`, SLA threshold gates |
| **`evals`** | `ai_eval` | Zero-key deterministic checks plus DeepEval, Ragas, and Promptfoo normalizers |
| **`explore`** | `exploratory` | `Explore -> Capture -> Compile -> Replay`, Visual QA, approval-gated selector healing |
| **Notifiers** | `integrations` | Deduplicated **Jira** issues, **Slack** Block Kit, **MS Teams** cards, **GitHub** sticky PR comments |

## Quickstart

```bash
# Install QAMesh (core only, zero Node/AI dependencies)
uv pip install .

# Or install the full workspace with all engine extras
uv sync --all-extras --group dev
uv run playwright install --only-shell chromium

# Verify your environment and run the 10-second storefront demo
uv run qamesh doctor
uv run python examples/storefront-qa/run_demo.py --export-report
```

Open `examples/storefront-qa/.qamesh/report-bundle/report.html` directly in any browser to see a full multi-layer report.

Run your own suite and generate a portable HTML report:

```bash
uv run qamesh validate-config --config qamesh.yaml
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

## Documentation

Full guides, configuration references, and examples live in our documentation site:

- **[Getting Started](docs/en/getting-started/overview.md)** — Language support, [existing project setup](docs/en/getting-started/existing-project.md), and [new project setup](docs/en/getting-started/new-project.md)
- **[Test Guides](docs/en/guides/web-playwright.md)** — [Web](docs/en/guides/web-playwright.md) · [Mobile](docs/en/guides/mobile-mobilewright.md) · [API](docs/en/guides/api.md) · [Accessibility](docs/en/guides/accessibility.md) · [k6](docs/en/guides/performance-k6.md) · [AI Evals](docs/en/guides/ai-evals.md) · [Explore & Healing](docs/en/guides/explore-healing.md)
- **[Reports & CI](docs/en/reports/generating-reports.md)** — [Generating reports](docs/en/reports/generating-reports.md), [customizing reports](docs/en/reports/customizing-reports.md), [flakiness & tracing](docs/en/reports/analytics-tracing.md), and [CI/CD & notifiers](docs/en/reports/ci-and-notifiers.md)
- **[Reference](docs/en/reference/configuration.md)** — [`qamesh.yaml`](docs/en/reference/configuration.md) · [CLI](docs/en/reference/cli.md) · [`pytest` fixtures](docs/en/reference/pytest-fixtures.md) · [MCP server](docs/en/reference/mcp.md) · [Plugins](docs/en/reference/plugins.md)
- **[Simple QA FAQ](docs/en/faq.md)** — Plain-language answers to common QA questions

Languages: **EN** (live) · `hi` · `es` · `fr` · `pt` (folder structure ready).

Preview the docs site locally:

```bash
uv run --with mkdocs-material mkdocs serve
```

## Contributing & License

See [CONTRIBUTING.md](CONTRIBUTING.md) for architecture contracts, development checks, and plugin authoring guidelines.
Licensed under the [MIT License](LICENSE).
