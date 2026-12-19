# Extending with Plugins

QAMesh uses `pluggy` entry points (`qamesh.engines` and `qamesh.notifiers`). You can add support for any test runner (such as Java Selenium, Cypress, or RestAssured) or any internal notification channel without modifying QAMesh core.

## Scaffold a Plugin Package

```bash
uv run qamesh plugin scaffold my_probe --kind both --out ./plugins
```

This creates a standalone starter package for both an `EngineAdapter` and a `NotifierPlugin`.

## Install & Verify

```bash
uv pip install ./plugins/qamesh-my-probe
uv run qamesh engines list
uv run qamesh notifiers list
```

See `CONTRIBUTING.md` in the repository for the full adapter and notifier contract checklist.
