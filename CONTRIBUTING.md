# Contributing to QAMesh

Thank you for contributing to **QAMesh**!

## Development Setup

```bash
uv sync --group dev
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

## Adding a New Engine Adapter (Without Editing Core)

QAMesh discovers engines via `pluggy` hooks and Python entry points (`qamesh.engines`).

1. Implement the `EngineAdapter` protocol from `qamesh.core.contracts.engine`:
   - `metadata -> EngineMetadata`
   - `validate_config(config: dict[str, Any]) -> None`
   - `setup(context: EngineContext) -> None`
   - `execute(request: ExecutionRequest, context: EngineContext) -> EngineResult`
   - `teardown(context: EngineContext) -> None`
2. Expose a plugin class implementing `@hookimpl def qamesh_register_engines(self) -> list[EngineAdapter]`.
3. Register it in your package's `pyproject.toml`:

```toml
[project.entry-points."qamesh.engines"]
my_engine = "my_package.adapter:MyEnginePlugin"
```

4. Verify your adapter or notifier with the built-in **QAMesh Plugin SDK (`qamesh.sdk`)**:

```bash
# Generate an external plugin package (engine, notifier, or both)
uv run qamesh plugin scaffold my_plugin --kind engine --out ./plugins
```

```python
from qamesh.sdk import verify_engine_adapter_contract, verify_notifier_plugin_contract

verify_engine_adapter_contract(MyEngineAdapter(), sample_options={...}, invalid_options={...})
verify_notifier_plugin_contract(MyNotifier(), sample_config={...}, invalid_config={...})
```

You can also add your adapter factory to `tests/contract/test_engine_adapter_contract.py` to confirm strict `EventSchemaV1` compliance and teardown guarantees.

## Coding Standards

- Keep `src/qamesh/core` strictly typed under `pyright` and independent of external AI SDKs or dashboard assets.
- Use `ruff format` and `ruff check` before committing.
- Never log secrets directly; rely on `redact_secrets` and `SecretRedactionFilter`.
