# QAMesh

**One trustworthy release report for QA and engineering teams running two or more testing layers.**

*AI-first, not AI-dependent.* Core execution, event normalization, SQLite persistence, and standalone HTML reporting run deterministically with **zero AI API keys** or Node.js build steps required.

---

## Why QAMesh?

Teams already use specialized tools for web, API, mobile, accessibility, performance, and AI evaluations. QAMesh brings results from two or more layers into one SQLite-backed history and a self-contained release report. IDE MCP, exploratory testing and healing, and third-party plugins are opt-in capabilities.

QAMesh injects W3C `traceparent` into supported requests. Backend correlation depends on the target service propagating or echoing that context; reports show a `MATCH` only when matching trace context is confirmed.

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

## Jump Right In

- **Existing project?** Follow [Setup on an Existing Project](getting-started/existing-project.md) without rewriting your tests.
- **Brand-new project?** Follow [Start a New Project](getting-started/new-project.md).
- **Wondering about languages?** Read [Overview & Language Support](getting-started/overview.md).
- **Want a quick look?** Run the [10-Second Storefront Demo](getting-started/demo.md).
- **Prefer plain Q&A?** Check the [Simple QA Engineer FAQ](faq.md).

## Built-in Engines

| Engine | Layer | What It Covers |
| :--- | :--- | :--- |
| `playwright` | `web` | YAML scenarios, `pytest` fixtures, or TypeScript Playwright bridge |
| `mobile` | `mobile` | Native `mobilecli` WebSocket RPC (Android/iOS) or TypeScript Mobilewright bridge |
| `appium` | `mobile` | Existing Appium suite command with normalized JUnit XML results |
| `cypress` | `web` | Cypress command with normalized JUnit reports from each spec |
| `robotframework` | `core` | Robot Framework command with normalized xUnit-compatible results |
| `selenium` | `web` | Existing Selenium suite command with normalized JUnit XML results |
| `api` | `api` | Declarative HTTPX runner or `pytest` fixture (`qamesh_httpx_client`) |
| `accessibility` | `accessibility` | `axe-core` / built-in WCAG 2.1 AA + DOM geometry checks (`overlap`, `clipping`, `touch_target`, `rtl`) |
| `k6` | `performance` | Grafana `k6` orchestration, NDJSON time-series, SLA threshold gates |
| `evals` | `ai_eval` | Zero-key deterministic checks plus DeepEval, Ragas, and Promptfoo normalizers |
| `explore` | `exploratory` | Explore -> Capture -> Compile -> Replay, Visual QA, approval-gated healing proposals |
| `dummy` | `core` | Reference adapter (`pass`, `fail`, `skip`, `mixed`) for offline checks |
