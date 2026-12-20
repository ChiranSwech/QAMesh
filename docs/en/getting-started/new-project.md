# Start a New Project

Start small with declarative YAML checks, then add more layers or `pytest` suites as your app grows.

## 1. Install QAMesh & Verify

```bash
uv pip install .
uv run qamesh doctor
```

If you plan to run browser or accessibility checks, install Chromium:

```bash
uv run playwright install --only-shell chromium
```

## 2. Create `qamesh.yaml`

Create this file in your project root:

```yaml
version: "1"
project_name: "new-shop-app"
environment: "local"

storage:
  sqlite_path: ".qamesh/qamesh.db"

execution:
  artifacts_dir: ".qamesh/artifacts"
  default_timeout_seconds: 120.0
  fail_fast: false

engines:
  api:
    enabled: true
    options:
      mode: "httpx"
      base_url: "http://127.0.0.1:8080"
      requests:
        - name: "health_check"
          method: "GET"
          url: "/api/health"
          expected_status: 200
```

## 3. Validate Your Config

```bash
uv run qamesh validate-config --config qamesh.yaml
```

## 4. Run & Open Your First Report

```bash
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

Double-click `.qamesh/report.html` to inspect results, timings, and redacted HTTP payloads.

## Next Steps

- Add browser checks with [Web (Playwright)](../guides/web-playwright.md).
- Add mobile checks with [Mobile (Mobilewright)](../guides/mobile-mobilewright.md).
- Add WCAG audits with [Accessibility](../guides/accessibility.md).
- Connect Slack, Teams, Jira, or GitHub PR comments in [CI/CD & Notifiers](../reports/ci-and-notifiers.md).
