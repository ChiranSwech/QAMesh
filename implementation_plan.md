# QAMesh — Implementation Plan

**Project Name:** `QAMesh` (`qamesh` Python package & CLI)  
**Core Axiom:** *Design around a stable execution and evidence model, not individual testing frameworks.* Every framework (Playwright, Mobilewright, pytest/HTTPX, k6, axe-core, DeepEval, Ragas, Promptfoo) acts as a pluggable adapter emitting normalized, versioned events and evidence.  
**Operating Principle:** *AI-first, not AI-dependent.* Core execution, event persistence, and CLI reporting run deterministically with zero AI API keys or dashboard dependencies.

---

## 1. Architecture Overview (Execution, Evidence & Phase 2 MCP)

```mermaid
flowchart TD
    User["QA Engineer / CI Pipeline"]
    IDE["IDE AI Assistant (Claude Code, Cursor, VS Code, Antigravity)"]

    subgraph Entry["Interfaces"]
        CLI["qamesh CLI (Zero-AI Core)"]
        MCP["qamesh MCP Server (Phase 2 - qamesh mcp)"]
    end

    subgraph Kernel["QAMesh Core (Lightweight, Pure Python, Strict Pyright)"]
        Config["Pydantic v2 Config & Secret Redactor"]
        Registry["pluggy Plugin Registry (Engines & Notifiers)"]
        Orchestrator["Execution Orchestrator & SessionLock"]
        Schema["Versioned Event & Evidence Model (EventSchema v1)"]
        Store["Storage Protocol -> SQLiteStore (Default)"]
        NotifierBase["NotifierPlugin Contract (Hooks Ready Early)"]
    end

    subgraph Adapters["Pluggable Engine Adapters (Optional Extras)"]
        Dummy["Dummy Engine (Phase 0)"]
        Web["Playwright Adapter (Phase 1)"]
        API["HTTPX / pytest API Adapter (Phase 1)"]
        Mobile["Mobilewright Adapter (Phase 4)"]
        A11y["axe-core / Geometry / Pa11y (Phase 4)"]
        Perf["k6 Orchestrator (Phase 5)"]
        Eval["DeepEval / Ragas / Promptfoo (Phase 5)"]
    end

    subgraph OptionalUI["Optional Presentation & Integrations"]
        Dash["React + Vite + pnpm + ECharts Dashboard (Phase 3)"]
        Ext["Jira / Slack / Teams / GitHub PR Notifiers (Phase 7)"]
    end

    User --> CLI
    IDE --> MCP
    CLI --> Orchestrator
    MCP --> Orchestrator
    Orchestrator --> Config
    Orchestrator --> Registry
    Registry --> Adapters
    Adapters --> Schema
    Schema --> Store
    Orchestrator --> NotifierBase
    Store --> Dash
    NotifierBase --> Ext
```

---

## 2. Revised Roadmap (Phases 0–7, with MCP in Phase 2)

| Phase | Target | Scope & Key Deliverables | Priority |
| :--- | :--- | :--- | :--- |
| **Phase 0** | `v0.0.1` | `docs/PROPOSAL.md`, core microkernel, `EventSchema v1`, `EngineAdapter` & `NotifierPlugin` contracts, `pluggy` registry, SQLite store, CLI skeleton, working dummy engine, adapter contract tests, CI workflow | **Critical** |
| **Phase 1** | `v0.1.0` | Web + API testing: Playwright adapter (native Python + existing TS suite bridge), HTTPX + `pytest` API adapter, W3C `traceparent` correlation, screenshot/trace artifact capture, deterministic CLI run reports | **Critical** |
| **Phase 2** | `v0.2.0` | **QAMesh MCP Server + IDE AI integration**: deterministic discovery, test execution, failure evidence retrieval, cross-layer correlation tools, MCP Resources/Prompts, action permission gates (`stdio` + `streamable-http`) | **High** |
| **Phase 3** | `v0.3.0` | Optional Unified Dashboard (`dashboard/`): React + TypeScript + Vite + `pnpm` + ECharts, run timeline, evidence/trace inspector, historical pass/flake trends (`qamesh report serve` / static export; core CLI remains standalone) | **High** |
| **Phase 4** | `v0.4.0` | Mobile + Accessibility: Mobilewright adapter (native Python async WebSocket JSON-RPC client for `mobilecli` + optional TS bridge), in-session `axe-core` + geometry overlap/clipping checks + optional `Pa11y`, multi-device profiles | **High** |
| **Phase 5** | `v0.5.0` | Performance + AI Evals: `k6` subprocess orchestrator (`--summary-export` + time-series JSON & SLA gates) + unified `EvalResult` adapters for DeepEval, Ragas, and Promptfoo | **Medium** |
| **Phase 6** | `v0.6.0` | Autonomous Exploration + Visual Intelligence: `Explore -> Capture -> Compile -> Replay`, multi-device persona swarm (`pierridotite/mobile-agent-testers` matrix pattern), transparent non-silent self-healing proposals, bounding-box + screenshot visual QA | **High** |
| **Phase 7** | `v0.7.0` | Enterprise Integrations & Advanced Analytics: fingerprint-deduplicated Jira tickets, Slack Block Kit, MS Teams Adaptive Cards, GitHub sticky PR comments (implementing the Phase 0/1 `NotifierPlugin` contract), risk-based test selection, plugin SDK | **Medium** |

---

## 3. Phase 2 Deep-Dive: QAMesh MCP Server & IDE Integration Strategy

Because MCP is pulled forward to **Phase 2**, its design must fit cleanly on top of Phases 0–1 without introducing AI API key requirements or heavy dependencies into `qamesh` core.

### 3.1 Packaging & Transports
- Ship MCP as an optional extra (`pip install "qamesh[mcp]"` / `uv add "qamesh[mcp]"`), powered by the official `mcp` Python SDK (`MCPServer` / `FastMCP` pattern).
- **Transports:**
  - `stdio` (`qamesh mcp serve`) — default for local IDE clients (Claude Code, Cursor, VS Code, Antigravity).
  - `streamable-http` (`qamesh mcp serve --transport streamable-http --port 8765`) — for remote runners, containers, or team QA environments.
- **Zero-API-Key Intelligence:** The IDE's LLM provides reasoning; QAMesh MCP exposes deterministic project discovery, test execution, and structured evidence retrieval.

### 3.2 Three-Layer Decoupling (Avoiding Fragile Wrapper Chains)
1. **Layer 1 — Native Engine Adapters:** Playwright, HTTPX/pytest, Mobilewright, k6, and Eval runners emit canonical `TestEvent` records into SQLite.
2. **Layer 2 — Optional Interactive Exploration (Phase 6):** External Playwright/Mobilewright MCP servers can be attached later for exploratory sessions, guarded by QAMesh's `SessionLock` so two agents never hijack the same browser or device.
3. **Layer 3 — QAMesh Platform MCP (Phase 2):** Exposes clean, high-level orchestration, execution, failure investigation, and reporting primitives directly over the Phase 0 core.

### 3.3 Phase 2 Deterministic MCP Surface (MVP) vs. Later Phases

| MCP Capability | Phase 2 (Deterministic MVP) | Phase 4–6 Extensions |
| :--- | :--- | :--- |
| **Discovery Tools** | `inspect_project`, `list_engines`, `discover_routes` (static/test-tree) | `compare_devices`, `identify_test_gaps` |
| **Planning & Execution Tools** | `create_test_plan` (structured rule/filter plan), `run_suite`, `run_test`, `run_api_tests` | `run_mobile_suite`, `scan_accessibility`, `run_k6_profile`, `run_llm_evals` |
| **Investigation & Reporting Tools** | `inspect_failure`, `correlate_evidence`, `cluster_failures` (rule/fingerprint grouping), `get_run_summary`, `get_quality_trends`, `open_report` | `explore_device`, `analyse_visual_accessibility`, `generate_test_draft`, `replay_exploration` |
| **MCP Resources** | `qamesh://config` (redacted), `qamesh://engines`, `qamesh://runs/latest`, `qamesh://runs/{run_id}` | `qamesh://devices`, `qamesh://coverage`, `qamesh://trends` |
| **MCP Prompts** | `investigate-failure`, `plan-regression-run`, `release-readiness-summary` | `exploratory-charter`, `accessibility-audit`, `eval-regression-review` |

### 3.4 MCP Safety & Governance Built into Core
- **Permission Profiles:** `read_only` (inspect/summarize only), `execute` (run deterministic suites), `author` (Phase 6 draft test generation with approval required).
- **Deterministic Truth Rule:** Tools return structured execution facts (`run_id`, `status`, `exit_code`, `evidence_paths`, `error_fingerprint`); MCP responses never invent pass results without stored execution rows.
- **Session Ownership & Timeouts:** Every `run_suite`/`run_test` call runs under `ExecutionPolicy` timeouts and `SessionLock` guards.

---

## 4. Standardized Toolchain & Dependency Policy

| Area | Decision | Implementation Policy |
| :--- | :--- | :--- |
| Package Manager & Build | `uv` + `pyproject.toml` + `hatchling` | Core dependencies kept minimal (`pydantic`, `pluggy`, `typer` or `click` — lightweight CLI, `structlog`/stdlib logging, `pyyaml`). |
| Extras Separation | Optional extras in `pyproject.toml` | `[web]`, `[api]`, `[mcp]`, `[mobile]`, `[perf]`, `[evals]`, `[ai]`, `[dev]`; core never requires AI SDKs or Node/dashboard assets. |
| Linting & Formatting | `ruff` | Enforced in pre-commit/CI (`ruff check` + `ruff format --check`). |
| Type Checking | `pyright` (strict on core & schemas) | Strict mode on `src/qamesh/core/**`; single type checker (no `mypy` duplication). |
| Testing | `pytest` | Unit, SQLite integration, CLI tests, and reusable `EngineAdapter` contract suite. |
| Plugin System | `pluggy` + Python entry points | Hookspecs (`qamesh_register_engines`, `qamesh_register_notifiers`) + `qamesh.engines` / `qamesh.notifiers` entry points. |
| Storage | `SQLite` (stdlib `sqlite3`) behind `RunStore` protocol | Migration-versioned schema; future PostgreSQL & object storage plug in without touching engines. |
| Dashboard (Phase 3+) | React + TypeScript + Vite + `pnpm` + ECharts | Lives in `dashboard/`; strictly optional companion to CLI. |

---

## 5. Immediate Execution Plan (Deliverables A, B & C)

Upon approval, execution proceeds strictly in two steps: **First write `docs/PROPOSAL.md`**, **then scaffold and verify Phase 0**.

### Deliverable A — Refined Proposal (`docs/PROPOSAL.md`)
Write `docs/PROPOSAL.md` incorporating all finalized QAMesh decisions and architectural refinements:
- Product vision, core principles (*AI-first, not AI-dependent*; *engine-agnostic execution & evidence model*).
- Core architecture and component boundaries (Kernel, Engines, Storage, Notifier Contract, Optional Dashboard, MCP).
- Dual-mode adapter pattern (Native Python vs. External Runner Bridge) and `axe-core` vs. `Pa11y` strategy.
- Revised 8-phase roadmap (`Phase 0` through `Phase 7` with MCP in `Phase 2` and Notifications contract early / Jira+Slack+Teams in `Phase 7`).
- Full Phase 2 MCP tool/resource/prompt specification and 3-layer separation.
- Toolchain pinning policy, security/redaction rules, and MVP vs. future boundaries.

### Deliverable B — Phase 0 Scaffolding Checklist (10 Mandatory Items)

Planned repository layout for Phase 0:

```text
qamesh/
├── pyproject.toml
├── README.md
├── CONTRIBUTING.md
├── .github/
│   └── workflows/
│       └── ci.yml
├── docs/
│   └── PROPOSAL.md
├── src/
│   └── qamesh/
│       ├── __init__.py
│       ├── py.typed
│       ├── cli/
│       │   ├── __init__.py
│       │   └── app.py
│       ├── core/
│       │   ├── __init__.py
│       │   ├── config/
│       │   │   ├── __init__.py
│       │   │   ├── loader.py
│       │   │   └── models.py
│       │   ├── contracts/
│       │   │   ├── __init__.py
│       │   │   ├── engine.py
│       │   │   └── notifier.py
│       │   ├── events/
│       │   │   ├── __init__.py
│       │   │   └── schema_v1.py
│       │   ├── execution/
│       │   │   ├── __init__.py
│       │   │   ├── context.py
│       │   │   ├── locks.py
│       │   │   └── runner.py
│       │   ├── logging.py
│       │   ├── plugins/
│       │   │   ├── __init__.py
│       │   │   ├── hookspecs.py
│       │   │   └── registry.py
│       │   └── storage/
│       │       ├── __init__.py
│       │       ├── base.py
│       │       └── sqlite.py
│       └── engines/
│           ├── __init__.py
│           └── dummy/
│               ├── __init__.py
│               └── adapter.py
└── tests/
    ├── contract/
    │   └── test_engine_adapter_contract.py
    ├── integration/
    │   ├── test_cli_flow.py
    │   └── test_sqlite_store.py
    └── unit/
        ├── test_config.py
        ├── test_event_schema.py
        └── test_plugin_registry.py
```

Detailed implementation steps for each checklist item:

1. **`pyproject.toml` (`uv` + `hatchling`)**
   - Package metadata for `qamesh`, `requires-python = ">=3.11"`, CLI script entrypoint `qamesh = "qamesh.cli.app:main"`, `pluggy` entry point group `qamesh.engines` registering `dummy = "qamesh.engines.dummy.adapter:DummyEnginePlugin"`.
   - Pinned lower/upper compatible bounds for core dependencies (`pydantic`, `pluggy`, `pyyaml`, `typer` / `rich` or minimal stdlib/click) and `[dependency-groups] dev` (`pytest`, `ruff`, `pyright`).
   - Strict `[tool.pyright]`, `[tool.ruff]`, and `[tool.pytest.ini_options]` configuration.
2. **Versioned Event Schema v1 (`core/events/schema_v1.py`)**
   - Strict Pydantic v2 models (`ConfigDict(extra="forbid", frozen=True)` where appropriate): `EventSchemaV1`, `RunRecord`, `EvidenceRef`, `ExecutionError`, `LayerType`, `EventStatus`.
   - Explicit `schema_version: Literal["1.0.0"]`, `run_id`, `event_id`, `trace_id`, `span_id`, `parent_span_id`, `engine_name`, `suite_name`, `test_case`, `status`, `started_at`, `ended_at`, `duration_ms`, `metrics`, `evidence`, `environment`, and `error_fingerprint`.
3. **`EngineAdapter` & `NotifierPlugin` Contracts (`core/contracts/`)**
   - `EngineMetadata`, `EngineCapability`, `ExecutionRequest`, `EngineContext`, `SessionLock` interface, and `EngineAdapter` Python `Protocol` with lifecycle methods (`validate_config`, `setup`, `execute`, `teardown`).
   - Early `NotifierPlugin` protocol (`on_run_completed(run, events)`) and no-op dispatcher hook in `ExecutionRunner` so Phase 7 integrations attach cleanly without touching core execution.
4. **`pluggy`-Based Engine Registry (`core/plugins/`)**
   - Define `@hookspec` declarations (`register_engines`, `register_notifiers`), load built-in and `importlib.metadata.entry_points(group="qamesh.engines")` external plugins without modifying core code, and provide clear duplicate/invalid-plugin diagnostics.
5. **SQLite Storage Layer (`core/storage/`)**
   - `RunStore` protocol + `SQLiteStore` implementation using WAL mode and parameterized queries.
   - Tables: `schema_migrations`, `runs`, `events`, `evidence` (normalized with JSON metadata & indexed by `run_id`, `trace_id`, `engine_name`, `status`).
6. **CLI Skeleton (`cli/app.py`)**
   - Commands: `qamesh doctor`, `qamesh validate-config`, `qamesh engines list`, `qamesh run --engine <name>`, `qamesh runs list`, `qamesh runs show <run_id>` (with `--json` output flag for scriptability and CI checks).
7. **Working Dummy Engine (`engines/dummy/adapter.py`)**
   - Registered strictly via the `pluggy` entry point (proving core independence), supports deterministic `pass`, `fail`, and `skip` scenarios, generates a lightweight sample evidence file, and emits valid `EventSchemaV1` events.
8. **Engine Adapter Contract Tests (`tests/contract/test_engine_adapter_contract.py`)**
   - Reusable pytest fixture/test suite validating that any `EngineAdapter` exposes valid metadata, validates config, runs lifecycle hooks (`setup -> execute -> teardown` even on error), emits schema-valid `EventSchemaV1` objects, and works through `ExecutionRunner` + `SQLiteStore`.
9. **Configuration Validation & Logging (`core/config/`, `core/logging.py`)**
   - Pydantic v2 `QAMeshConfig` validated before execution from `qamesh.yaml` + env overrides, with secret redaction filter for logs/output and structured JSON/console logging.
10. **CI Workflow & Developer Documentation**
    - `.github/workflows/ci.yml` running `uv sync --locked` (or `--frozen`), `ruff check`, `ruff format --check`, `pyright`, and `pytest` on Linux and Windows.
    - `README.md` (with quickstart, architecture summary, and roadmap) and `CONTRIBUTING.md` (how to write & test a new engine adapter).

---

## 6. Phase 0 Acceptance Criteria & Verification Plan

Every criterion below will be verified with actual command execution in this workspace before moving to Phase 1:

1. **Clean Environment Install:** `uv sync` + isolated `uv venv` install (`pip install .`) succeeds cleanly with zero AI/dashboard dependencies.
2. **Engine Discovery:** `uv run qamesh engines list` discovers `dummy` through `pluggy` entry points.
3. **Dummy Engine Execution:** `uv run qamesh run --engine dummy` executes deterministic scenarios and exits with accurate status code.
4. **Standardized Event Emission:** Output validates strictly against `EventSchemaV1` (`schema_version == "1.0.0"`).
5. **SQLite Persistence:** Events, run metadata, and evidence refs are persisted in `.qamesh/qamesh.db` (or configured SQLite path).
6. **CLI Retrieval:** `uv run qamesh runs list` and `uv run qamesh runs show <run_id>` retrieve and display persisted results cleanly.
7. **Contract Validation & Quality Gates:** `uv run pytest` (unit, integration, and `DummyEngine` contract tests), `uv run ruff check .`, `uv run ruff format --check .`, and `uv run pyright` all pass with zero errors.
8. **Zero-Core-Edit Extensibility:** A test plugin dynamically registered via `pluggy` executes through `ExecutionRunner` and persists events to SQLite without touching any file in `src/qamesh/core/`.
