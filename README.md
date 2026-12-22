<div align="center">

<a href="https://github.com/ChiranSwech/QAMesh">
  <img src="docs/assets/qamesh-logo.png" alt="qaMesh" width="540" />
</a>

<h3>One trustworthy release report across your testing layers.</h3>

*AI-first, not AI-dependent.* Deterministic execution, W3C trace correlation, SQLite persistence, and portable single-file HTML reports—with **zero mandatory AI API keys** or Node.js build steps.

[![CI](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml/badge.svg)](https://github.com/ChiranSwech/QAMesh/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue.svg)
![Version](https://img.shields.io/badge/version-0.7.0-6366f1.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)

[**Documentation (EN)**](docs/en/index.md) · [**Quickstart**](docs/en/getting-started/existing-project.md) · [**Test Guides**](docs/en/guides/web-playwright.md) · [**Reports & CI**](docs/en/reports/generating-reports.md) · [**Product Roadmap**](docs/en/roadmap/qamesh-remediation-plan.md) · [**FAQ**](docs/en/faq.md)

</div>

---

## Why QAMesh

QAMesh is for QA and engineering teams that run two or more testing layers—web, API, mobile, accessibility, performance, or AI evaluations—and need one trustworthy release report. Results, screenshots, traces, and metrics often live in disconnected silos.

**QAMesh unifies every layer behind one stable execution and evidence model:**

- **Engine-agnostic microkernel:** Every framework plugs in behind an `EngineAdapter` protocol and `pluggy` entry point, emitting immutable `EventSchemaV1` records.
- **Test apps in any language:** Core runs on Python 3.11+, while testing Java, C#, Node.js, Go, PHP, Ruby, Python, Android, or iOS apps—using YAML, `pytest`, TypeScript Playwright, TypeScript Mobilewright, or `k6` JS.
- **W3C trace context:** QAMesh injects `traceparent` into supported requests. End-to-end backend correlation depends on the target service propagating or echoing that context; reports mark confirmed matches.
- **Self-contained offline HTML reports:** Generate a single `file://`-ready HTML5 report with embedded charts, redacted HTTP exchanges, trace swimlanes, and base64 screenshots—plus an optional live React dashboard.
- **Security controls:** Secret redaction for supported text and structured fields, fail-closed Host/Origin controls, configurable screenshot and trace capture, and per-device `SessionLock` guards. Binary screenshots and trace archives can still contain sensitive data.
- **Opt-in capabilities:** The IDE MCP server (`qamesh[mcp]`), exploratory testing and healing, and third-party plugins are optional additions.

Redaction has clear limits: QAMesh masks supported text and structured secrets, but it does not inspect screenshot pixels, opaque trace archives, or arbitrary application PII. Use failure-only or disabled capture where appropriate and set short CI artifact retention.

The live dashboard pages run events from SQLite and keeps its event response bounded. Offline dashboard bundles retain full run data. Single-file reports do too by default, with an optional per-run event detail cap such as `qamesh report export --single-file --event-limit 1000`. Run summaries remain complete in bounded exports, and the report labels which event details were omitted.

| Redacted automatically | Not redacted automatically |
| :--- | :--- |
| Supported text logs, headers, tokens, DSNs, URL credentials/query secrets, sensitive JSON keys/values, and displayed artifact paths | Pixels in binary screenshots, Playwright trace ZIP contents, and arbitrary free-text PII in app payloads |

For Playwright, set `capture_screenshot: "on_failure" | "never"` and `capture_trace: "on_failure" | "never"` as needed. Protect remote report access with `--auth-token` and `--allowed-host`, and use short CI artifact retention.

## Architecture at a Glance

```mermaid
flowchart TB
    CLI["qamesh CLI (Zero-AI Core)"] --> Runner["ExecutionRunner & SessionLock"]
    MCP["qamesh MCP Server (IDE AI)"] --> Runner
    Runner --> Layers["Web · Mobile · API · Accessibility · k6 · AI Evals · Explore"]
    Layers --> Schema["EventSchemaV1 & Error Fingerprint"]
    Schema --> Store["SQLite WAL Store (qamesh.db)"]
    Store --> Reports["Standalone HTML · Live Dashboard · Markdown/JSON"]
    Store --> Notifiers["Slack · MS Teams · Jira · GitHub PR/Checks · Xray · TestRail"]
```

## Built-in Ecosystem

| Component | Layer | Capabilities |
| :--- | :--- | :--- |
| **`playwright`** | `web` | YAML scenarios, `pytest` fixtures, TS bridge, screenshots, traces, `traceparent` |
| **`mobile`** | `mobile` | Mobilewright dual-mode: pure-Python `mobilecli` WS RPC (17 actions) & TS bridge for Android/iOS |
| **`appium`** | `mobile` | Runs existing Appium suites through their native command and imports JUnit results |
| **`cypress`** | `web` | Runs Cypress with its built-in JUnit reporter and normalizes fresh per-spec reports |
| **`robotframework`** | `core` | Runs Robot Framework and normalizes its xUnit-compatible result report |
| **`selenium`** | `web` | Runs existing Selenium suites through their native command and imports JUnit results |
| **`api`** | `api` | Declarative HTTPX chains (`{var}` extract/assert), `pytest` fixture, W3C headers, secret redaction |
| **`accessibility`** | `accessibility` | `axe-core` / built-in WCAG 2.1 AA, DOM geometry checks (`overlap`, `clipping`, `touch_target`, `rtl`) |
| **`k6`** | `performance` | Grafana `k6` runner, NDJSON time-series, `TRACEPARENT`, SLA threshold gates |
| **`evals`** | `ai_eval` | Zero-key deterministic checks plus DeepEval, Ragas, and Promptfoo normalizers |
| **`explore`** | `exploratory` | `Explore -> Capture -> Compile -> Replay`, Visual QA, approval-gated selector healing |
| **Notifiers** | `integrations` | Deduplicated **Jira** issues, **Slack** Block Kit, **MS Teams** cards, **GitHub** PR comments and Checks, **Xray**, and **TestRail** result sync |

For Xray and TestRail, `qamesh notifiers check-mappings RUN_ID --notifier testrail|xray` diagnoses local test ID coverage without API calls. `qamesh notifiers testrail create-run` explicitly creates a TestRail run containing only the mapped cases from a stored QAMesh run.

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
- **[Product Remediation Roadmap](docs/en/roadmap/qamesh-remediation-plan.md)** — Staged work to improve analytics trust, team reporting, import coverage, scale, and hosted collaboration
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
