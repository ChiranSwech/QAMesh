# QAMesh — AI-First Hybrid Quality Engineering Platform

**Project status:** Active Implementation (Phase 4: Mobilewright + Accessibility & Geometry)  
**Project name:** QAMesh (`qamesh`)  
**Core design axiom:** *Design around a stable execution and evidence model, not around individual testing frameworks.*

---

## 1. Product Vision & Positioning

**QAMesh** is an open-source, AI-first hybrid quality engineering platform that connects heterogeneous software testing tools—web UI, native mobile, API validation, performance load testing, accessibility auditing, and AI/LLM evaluation—under a single execution, correlation, and evidence platform.

Modern engineering teams already rely on strong specialized tools such as Playwright, Mobilewright, `pytest` + `httpx`, Grafana `k6`, `axe-core`, DeepEval, Ragas, and Promptfoo. The gap is not the absence of another low-level test runner; it is fragmentation:

- Test runs, screenshots, traces, load summaries, and eval metrics live in separate silos.
- Failures across layers cannot easily be correlated to a shared request, route, or release.
- AI coding assistants inside IDEs lack a standardized, deterministic, evidence-backed quality control plane.

QAMesh solves this without forcing teams to abandon existing frameworks or rewrite working test suites.

### Product Positioning

> **QAMesh is an AI-first Hybrid Quality Engineering Platform that unifies testing engines, connects IDE-based AI assistants via MCP, and transforms execution evidence into actionable quality intelligence.**

**One platform. Every testing layer. One quality view.**

### Fundamental Principle: AI-First, Not AI-Dependent

1. **Deterministic core:** Installing and running QAMesh requires **no AI API key** and no optional web dashboard.
2. **Engine-agnostic core:** Playwright, Mobilewright, `pytest`/`httpx`, `k6`, `axe-core`, DeepEval, Ragas, and Promptfoo all operate as pluggable adapters emitting versioned `EventSchema v1` records and structured evidence references.
3. **Evidence over speculation:** AI assistants inspect real execution artifacts; they never fabricate test passes or silently convert failed tests into passing ones.

---

## 2. Architecture & Component Responsibilities

### 2.1 High-Level Architecture

```text
  QA Engineer (CLI)                  IDE AI Assistant (Claude Code, Cursor, VS Code, Antigravity)
         │                                              │
         ▼                                              ▼
   [ qamesh CLI ]                               [ qamesh MCP Server ]   (Phase 2, optional [mcp])
         │                                              │
         └──────────────────────┬───────────────────────┘
                                ▼
                  [ QAMesh Core Microkernel ]
      ┌─────────────┬─────────────────┬──────────────────┐
      │ Config &    │ pluggy Plugin   │ ExecutionRunner  │
      │ Redaction   │ Registry        │ & SessionLock    │
      └──────┬──────┴────────┬────────┴────────┬─────────┘
             │               │                 │
             ▼               ▼                 ▼
     [ EventSchema v1 ] [ RunStore ]    [ NotifierPlugin ]
     (trace_id / span)  (SQLite -> PG)  (Early Contract)
             ▲
             │  Normalized Events + Evidence
   ┌─────────┴─────────────────────────────────────────┐
   │                EngineAdapter Plugins               │
   │ Dummy │ Playwright │ HTTPX/pytest │ Mobilewright │ │
   │       │            │              │ k6 │ Evals   │ │
   └───────────────────────────────────────────────────┘
```

### 2.2 Component Responsibilities

| Component | Module Path | Responsibility |
| :--- | :--- | :--- |
| **CLI** | `src/qamesh/cli/` | Deterministic CLI (`doctor`, `validate-config`, `engines`, `run`, `runs`) with human and `--json` output. |
| **Core Configuration** | `src/qamesh/core/config/` | Pydantic v2 YAML + environment config validation and automatic secret redaction. |
| **Contracts** | `src/qamesh/core/contracts/` | Strict `Protocol` definitions for `EngineAdapter`, `NotifierPlugin`, lifecycle contexts, and capabilities. |
| **Event & Evidence Model** | `src/qamesh/core/events/` | Versioned `EventSchemaV1` (`schema_version = "1.0.0"`), W3C `trace_id`/`span_id` correlation, `EvidenceRef`, and `error_fingerprint`. |
| **Execution Control Plane** | `src/qamesh/core/execution/` | Run orchestration, timeouts, `SessionLock` ownership guards, and safe error/teardown handling. |
| **Plugin Registry** | `src/qamesh/core/plugins/` | `pluggy` hookspecs and `importlib.metadata` entry-point discovery so engines register externally without editing core. |
| **Storage Layer** | `src/qamesh/core/storage/` | `RunStore` abstraction backed initially by SQLite (WAL mode + schema migrations), extensible to PostgreSQL/object stores. |
| **Engine Adapters** | `src/qamesh/engines/` | Pluggable adapters (`dummy` in Phase 0; Web/API/Mobile/A11y/Perf/Eval in later phases). |
| **MCP Server (Phase 2)** | `src/qamesh/mcp/` | Optional `[mcp]` extra exposing deterministic discovery, execution, inspection, and reporting over `stdio` and `streamable-http`. |
| **Dashboard (Phase 3)** | `dashboard/` | Optional React + TypeScript + Vite + `pnpm` + ECharts web interface consuming stored runs and evidence. |

### 2.3 Key Architectural Design Decisions

1. **Dual-Mode Engine Adapters (Native Python + External Runner Bridge):**
   - *Native Python mode:* First-class `pytest` fixtures and Python wrappers (`playwright`, `httpx`, native Python async WebSocket JSON-RPC client for `mobilecli`, `deepeval`/`ragas`).
   - *Runner Bridge mode:* Managed subprocess execution for existing test suites (`npx playwright test`, `mobilewright`, `k6 run`, `promptfoo eval`) that normalizes native JSON/trace outputs into `EventSchemaV1` without forcing teams to rewrite tests.
2. **Up-Front Cross-Layer Correlation:**
   - Timestamp matching alone breaks under parallel execution. Every event includes `trace_id`, `span_id`, `parent_span_id`, and `error_fingerprint`, enabling W3C `traceparent` propagation across browser actions, API requests, performance runs, and backend logs.
3. **Accessibility Layer Strategy (`axe-core` Primary, `Pa11y` Optional):**
   - `axe-core` runs directly inside an active authenticated Playwright session (`axe-playwright-python` / `@axe-core/playwright`), avoiding duplicate browser launches and preserving auth state.
   - Deterministic bounding-box geometry checks (overlap, clipping, touch target size, RTL geometry) augment `axe-core`, while `Pa11y` remains optional for standalone unauthenticated URL audits.
4. **Early Notification Architecture, Deferred Connectors:**
   - `NotifierPlugin` hooks and event dispatch boundaries exist in Phase 0/1 so core orchestration never has to be retrofitted, while concrete Jira (fingerprint-deduplicated), Slack, Microsoft Teams, and GitHub PR connectors ship after the reporting pipeline matures.

---

## 3. Revised Roadmap & Milestones (MCP Pulled Forward to Phase 2)

| Phase | Target | Scope | Priority |
| :--- | :--- | :--- | :--- |
| **Phase 0** | `v0.0.1` | Core architecture, `EventSchemaV1`, `EngineAdapter` & `NotifierPlugin` contracts, `pluggy` registry, SQLite storage, CLI skeleton, working `dummy` engine, adapter contract tests, CI workflow, `docs/PROPOSAL.md` | **Critical** |
| **Phase 1** | `v0.1.0` | Web + API testing: Playwright adapter (native Python + existing TS suite bridge), HTTPX + `pytest` API adapter, W3C `traceparent` header propagation, trace/screenshot evidence capture | **Critical** |
| **Phase 2** | `v0.2.0` | **QAMesh MCP Server + IDE AI assistant integration**: deterministic project discovery, test execution, failure evidence inspection, cross-layer correlation tools, MCP Resources & Prompts, permission gates | **High** |
| **Phase 3** | `v0.3.0` | Optional Unified Dashboard & Reporting (`React + TypeScript + Vite + pnpm + ECharts`): execution timeline, trace/screenshot inspector, historical trends, static bundle export (CLI works independently) | **High** |
| **Phase 4** | `v0.4.0` | Mobile + Accessibility: Mobilewright adapter (native Python WS JSON-RPC client for `mobilecli` + optional TS bridge), in-session `axe-core` + geometry checks + optional `Pa11y`, multi-device profiles | **High** |
| **Phase 5** | `v0.5.0` | Performance + AI Evaluations: `k6` orchestrator (`--summary-export` + time-series JSON & SLA gates) + DeepEval, Ragas, and Promptfoo adapters emitting normalized `EvalResult` events | **Medium** |
| **Phase 6** | `v0.6.0` | Autonomous Exploration + Test Generation + Visual Intelligence: `Explore -> Capture -> Compile -> Replay`, multi-device exploratory persona matrix (`pierridotite/mobile-agent-testers` pattern), transparent non-silent self-healing proposals, bounding-box + vision QA | **High** |
| **Phase 7** | `v0.7.0` | Integrations & Advanced Analytics: Jira (deduplicated via `error_fingerprint`), Slack Block Kit, Microsoft Teams Adaptive Cards, GitHub sticky PR comments, flakiness intelligence, risk-based selection, plugin SDK | **Medium** |

---

## 4. Technology Choices & Rationale

| Area | Selected Technology | Rationale |
| :--- | :--- | :--- |
| **Package Management** | `uv` | Fast, deterministic dependency resolution and virtual environment management with lockfiles. |
| **Project Configuration** | `pyproject.toml` (`hatchling`) | PEP 621 standard metadata, clean `src/` layout, entry points, and optional extras separation. |
| **Linting & Formatting** | `ruff` | Single ultra-fast linter and formatter replacing fragmented Python lint stacks. |
| **Type Checking** | `pyright` | Single strict static type checker across core interfaces and schemas (avoiding dual mypy/pyright maintenance). |
| **Testing & Contracts** | `pytest` | Standard Python test runner powering unit, integration, and reusable `EngineAdapter` contract suites. |
| **Plugin Registration** | `pluggy` | Battle-tested hook and entry-point plugin architecture (proven by `pytest` itself). |
| **Validation & Schemas** | `pydantic` v2 | Strict runtime validation, JSON Schema generation, and clean event schema versioning. |
| **Initial Database** | `SQLite` (stdlib `sqlite3`) | Zero-infrastructure persistence with WAL mode and schema versioning behind a `RunStore` abstraction. |
| **Dashboard (Phase 3)** | `React` + `TypeScript` + `Vite` + `pnpm` + `ECharts` | Rich interactive visualizations kept strictly optional so `qamesh` core remains light and Node-free. |

### Dependency Discipline
- Core package installs **no AI provider SDKs** (`openai`, `anthropic`, etc.) and **no browser/Node runtimes**.
- Heavy integrations ship under explicit extras (`[web]`, `[api]`, `[mcp]`, `[mobile]`, `[perf]`, `[evals]`, `[ai]`, `[dev]`).
- Supported dependency bounds are explicitly pinned and validated in CI.

---

## 5. MCP & IDE Integration Strategy (Phase 2)

Moving MCP to **Phase 2** makes QAMesh natively usable inside **Claude Code**, **Cursor**, **Visual Studio Code**, **Antigravity**, and other MCP-compatible IDEs as soon as Web + API execution works.

### 5.1 Three-Layer Integration Boundaries
1. **Layer 1 — Native Engine Adapters:** Deterministic test execution and evidence collection via CLI or MCP.
2. **Layer 2 — Optional Interactive Exploration (Phase 6):** External Playwright/Mobilewright exploration MCP servers attach only behind QAMesh's `SessionLock` to prevent two agents from controlling the same browser or device.
3. **Layer 3 — QAMesh Platform MCP:** Unified orchestration, discovery, execution, failure investigation, and reporting via the official `mcp` Python SDK (`qamesh[mcp]`), supporting both `stdio` (local IDE) and `streamable-http` (remote/CI).

### 5.2 Phase 2 Deterministic MCP Surface (Initial MVP)
Phase 2 intentionally limits MCP to deterministic, evidence-backed operations:

- **Discovery & Planning Tools:** `inspect_project`, `list_engines`, `discover_routes` (static/test discovery), `create_test_plan` (rule/filter plan).
- **Execution Tools:** `run_suite`, `run_test`, `run_api_tests`.
- **Investigation & Reporting Tools:** `inspect_failure`, `correlate_evidence`, `cluster_failures` (fingerprint/rule grouping), `get_run_summary`, `get_quality_trends`, `open_report`.
- **MCP Resources:** `qamesh://config` (redacted), `qamesh://engines`, `qamesh://runs/latest`, `qamesh://runs/{run_id}`.
- **MCP Prompts:** `investigate-failure`, `plan-regression-run`, `release-readiness-summary`.

Autonomous exploration (`explore_device`, `generate_test_draft`, `replay_exploration`) and visual AI analysis (`analyse_visual_accessibility`) join cleanly in **Phase 6** once Mobile, Accessibility, and Visual Intelligence engines exist.

---

## 6. Security, Reliability & Extensibility Principles

### Security & Privacy
- **Secret redaction:** Configuration values and log streams mask tokens, passwords, and API keys before writing to console, SQLite, or reports.
- **Explicit AI boundaries:** Core execution requires zero external LLM network calls; when AI features are enabled later, external payload transmission is opt-in and configurable.
- **Permission governance:** Execution profiles separate `read_only`, `execute`, and future `author` (test writing) permissions; destructive or file-mutating AI actions require explicit approval.

### Reliability & Evidence Integrity
- **Deterministic lifecycle:** Every adapter runs `validate_config -> setup -> execute -> teardown` with `teardown` guaranteed in `finally` blocks, configurable timeouts, and interruption handling.
- **Non-silent self-healing (Phase 6):** Proposed selector fixes never silently convert a failed run into a pass; original failures, proposed diffs, re-run evidence, and approval state are preserved separately.
- **Hypothesis vs. Fact:** Failure investigation separates confirmed evidence (HTTP 500 trace, DOM snapshot, stack trace) from AI hypotheses, and never claims WCAG compliance from screenshot inspection alone.

### Extensibility
- Any third-party package can expose an entry point under `qamesh.engines` or `qamesh.notifiers` and pass the shared `EngineAdapter` contract suite without touching `src/qamesh/core/`.

---

## 7. Scope Boundary: MVP (Phases 0–2) vs. Future Capabilities (Phases 3–7)

### MVP Scope (Phases 0–2)
- Installable, strictly typed Python core (`qamesh`) with `pluggy` plugin discovery and `EventSchemaV1`.
- SQLite run/event/evidence persistence and deterministic CLI (`doctor`, `validate-config`, `engines list`, `run`, `runs list`, `runs show`).
- Working `dummy` engine + adapter contract suite (Phase 0).
- Playwright Web + `httpx`/`pytest` API adapters with W3C `traceparent` correlation (Phase 1).
- Deterministic QAMesh MCP Server (`stdio` + `streamable-http`) for IDE assistants (Phase 2).

### Future Capabilities (Phases 3–7)
- Optional React + Vite + ECharts web dashboard and static report export (Phase 3).
- Mobilewright (`mobilecli`) + in-session `axe-core` + geometry accessibility + multi-device persona matrix (Phase 4).
- Grafana `k6` load testing + DeepEval, Ragas, and Promptfoo eval adapters (Phase 5).
- Autonomous exploration (`Explore -> Capture -> Compile -> Replay`), parallel persona swarm, transparent self-healing, and visual AI (Phase 6).
- Deduplicated Jira, Slack, MS Teams, GitHub PR notifiers, flakiness analytics, and risk-based test selection (Phase 7).
