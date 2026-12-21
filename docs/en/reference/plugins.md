# Extending with Plugins

QAMesh uses `pluggy` entry points (`qamesh.engines` and `qamesh.notifiers`). You can add support for any test runner (such as Java Selenium, Cypress, or RestAssured) or any internal notification channel without modifying QAMesh core.

## Scaffold a Plugin Package

```bash
uv run qamesh plugin scaffold my_probe --kind both --out ./plugins
```

This creates a standalone starter package for both an `EngineAdapter` and a `NotifierPlugin`.

Built-in Selenium and Appium integrations run a configured argv in the target project's own
language/toolchain and normalize matching JUnit XML reports. They do not add Selenium, Appium,
Java, Node.js, or a device server as QAMesh core dependencies. See the
[Selenium and Appium guide](../guides/selenium-appium.md) for setup and runner examples.

Cypress and Robot Framework use the same language-neutral contract. Cypress uses its built-in
JUnit reporter; Robot Framework uses `--xunit`. QAMesh imports only reports created or updated by
the current command. See the [Cypress and Robot Framework guide](../guides/cypress-robotframework.md).

The `github_checks` notifier publishes completed run outcomes as GitHub Check Runs. It needs a
GitHub App installation token with `Checks: write`; see the [CI/CD and Notifiers guide](../reports/ci-and-notifiers.md).

## Install & Verify

```bash
uv pip install ./plugins/qamesh-my-probe
uv run qamesh engines list
uv run qamesh notifiers list
```

See `CONTRIBUTING.md` in the repository for the full adapter and notifier contract checklist.
