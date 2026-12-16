# QAMesh

**AI-first hybrid quality engineering platform** built around a unified, engine-agnostic execution and evidence model.

> **AI-first, not AI-dependent.** Core test execution, event normalization, SQLite persistence, and CLI reporting run deterministically with zero AI API keys or dashboard dependencies.

---

## Current Status: Phase 0 (Foundation)

- Versioned `EventSchemaV1` (`schema_version = "1.0.0"`) with W3C `trace_id` / `span_id` correlation and deterministic `error_fingerprint`
- Strict `EngineAdapter` and `NotifierPlugin` Python protocols
- `pluggy`-based plugin discovery (`qamesh.engines`, `qamesh.notifiers`)
- SQLite `RunStore` with WAL mode and versioned migrations
- Deterministic `qamesh` CLI and `dummy` reference engine
- Reusable `EngineAdapter` contract tests

See [docs/PROPOSAL.md](docs/PROPOSAL.md) for the complete architecture, MCP strategy, and Phases 0–7 roadmap.

---

## Quickstart

Requires Python `>=3.11` and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ChiranSwech/QAMesh.git
cd QAMesh

# Install QAMesh and development tools
uv sync --group dev

# Verify environment and plugin discovery
uv run qamesh doctor
uv run qamesh engines list

# Execute the deterministic dummy engine
uv run qamesh run --engine dummy
uv run qamesh run --engine dummy --scenario mixed

# Retrieve stored runs and events from SQLite
uv run qamesh runs list
uv run qamesh runs show <run_id>
```

---

## Development Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on writing and verifying external `EngineAdapter` plugins.
