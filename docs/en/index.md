# QAMesh

**One unified execution and evidence control plane for Web, Mobile, API, Accessibility, Performance, and AI Evaluations.**

*AI-first, not AI-dependent.* Core execution, event normalization, SQLite persistence, and standalone HTML reporting run deterministically with **zero AI API keys** or Node.js build steps required.

---

## Why QAMesh?

Teams already use specialized tools—Playwright for web, Mobilewright for Android/iOS, `httpx`/`pytest` for APIs, `axe-core` for WCAG, Grafana `k6` for load testing, and DeepEval/Ragas/Promptfoo for AI evals. QAMesh runs them behind one `qamesh.yaml` config, links them with W3C `trace_id`, saves everything to SQLite, and produces a single self-contained HTML report.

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
| `api` | `api` | Declarative HTTPX runner or `pytest` fixture (`qamesh_httpx_client`) |
| `accessibility` | `accessibility` | `axe-core` / built-in WCAG 2.1 AA + DOM geometry checks (`overlap`, `clipping`, `touch_target`, `rtl`) |
| `k6` | `performance` | Grafana `k6` orchestration, NDJSON time-series, SLA threshold gates |
| `evals` | `ai_eval` | Zero-key deterministic checks plus DeepEval, Ragas, and Promptfoo normalizers |
| `explore` | `exploratory` | Explore -> Capture -> Compile -> Replay, Visual QA, approval-gated healing proposals |
| `dummy` | `core` | Reference adapter (`pass`, `fail`, `skip`, `mixed`) for offline checks |
