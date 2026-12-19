# Web Testing (Playwright)

The `playwright` engine supports three modes: declarative YAML (`native`), Python `pytest` (`pytest`), and TypeScript bridge (`ts_bridge`).

=== "YAML (native)"

    ```yaml
    engines:
      playwright:
        enabled: true
        options:
          mode: "native"
          browser: "chromium"
          headless: true
          base_url: "http://127.0.0.1:8090"
          capture_screenshot: "always"
          capture_trace: "always"
          scenarios:
            - name: "checkout_flow"
              audit_accessibility: true
              actions:
                - action: "goto"
                  url: "/"
                - action: "fill"
                  selector: "#coupon-input"
                  value: "SAVE20"
                - action: "click"
                  selector: "#add-cart-btn"
                - action: "assert_text"
                  selector: "#cart-status"
                  text: "confirmed ($119.2)"
                - action: "assert_no_console_errors"
    ```

=== "pytest"

    ```python
    from typing import Any
    from playwright.sync_api import expect


    def test_checkout_and_wcag(qamesh_page: Any, qamesh_audit_accessibility: Any) -> None:
        qamesh_page.goto("/", wait_until="networkidle")
        qamesh_page.fill("#coupon-input", "SAVE20")
        qamesh_page.click("#add-cart-btn")
        expect(qamesh_page.locator("#cart-status")).to_contain_text("confirmed ($119.2)")

        report = qamesh_audit_accessibility(qamesh_page, assert_clean=True)
        assert report["counts"]["violations"] == 0
    ```

    Point `qamesh.yaml` to the folder:

    ```yaml
    engines:
      playwright:
        enabled: true
        options:
          mode: "pytest"
          base_url: "http://127.0.0.1:8090"
          pytest_paths: ["tests_web"]
    ```

=== "TypeScript bridge"

    ```yaml
    engines:
      playwright:
        enabled: true
        options:
          mode: "ts_bridge"
          ts_project_dir: "."
    ```

    QAMesh runs `npx playwright test --reporter=json` and normalizes results, attachments, and retries into `EventSchemaV1`.

## Useful CLI Overrides

```bash
# Run headed so you can watch the browser
uv run qamesh run --engine playwright --option playwright.headless=false

# Filter scenarios by substring
uv run qamesh run --engine playwright --filter checkout
```
