# Setup on an Existing Project

You do **not** need to rewrite your existing tests. Keep your suites and wrap them with a single `qamesh.yaml`.

## 1. Install QAMesh

=== "Full setup (all extras)"

    ```bash
    git clone https://github.com/ChiranSwech/QAMesh.git
    cd QAMesh
    uv sync --all-extras --group dev
    uv run playwright install --only-shell chromium
    ```

=== "Core only (lightweight)"

    ```bash
    uv pip install .
    ```

    Core already includes YAML execution, SQLite persistence, standalone HTML reports, and native `mobile` WebSocket RPC support.

## 2. Add `qamesh.yaml` to Your Project Root

Pick the tab that matches your existing test suite:

=== "Existing pytest suites"

    ```yaml
    version: "1"
    project_name: "my-service-qa"
    environment: "qa"

    engines:
      api:
        enabled: true
        options:
          mode: "pytest"
          base_url: "https://qa.example.com"
          pytest_paths: ["tests_api"]

      playwright:
        enabled: true
        options:
          mode: "pytest"
          base_url: "https://qa.example.com"
          pytest_paths: ["tests_web"]
    ```

=== "Existing Playwright (TypeScript)"

    ```yaml
    version: "1"
    project_name: "my-web-qa"
    environment: "qa"

    engines:
      playwright:
        enabled: true
        options:
          mode: "ts_bridge"
          ts_project_dir: "."
    ```

=== "Existing Mobilewright (TypeScript)"

    ```yaml
    version: "1"
    project_name: "my-mobile-qa"
    environment: "qa"

    engines:
      mobile:
        enabled: true
        options:
          mode: "ts_bridge"
          ts_project_dir: "./mobile-e2e"
          mobilewright_config: "mobilewright.config.ts"
          ts_args: ["--workers=1"]
    ```

=== "Existing k6 scripts"

    ```yaml
    version: "1"
    project_name: "my-load-qa"
    environment: "staging"

    engines:
      k6:
        enabled: true
        options:
          base_url: "https://staging.example.com"
          profiles:
            - name: "smoke_load"
              script_path: "k6/smoke.js"
              vus: 5
              duration: "30s"
    ```

## 3. Validate & Run

```bash
uv run qamesh validate-config --config qamesh.yaml
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

Open `.qamesh/report.html` directly in any browser.
