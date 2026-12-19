# QA Mesh Guide for QA Engineers (Simple FAQ)

This guide uses short lines and plain words. It helps QA teams use QA Mesh fast.

No code in your repo was changed.

---

## 1. What is QA Mesh?

QA Mesh is one tool for many tests.
It runs web, API, phone, speed, and AI tests.
It saves all results in one file.
It builds one easy report for your team.

---

## 2. Does it work only for Python, or any language?

**Short answer:** It tests apps in **any** language.

Your app can use:
- Java
- C# or .NET
- Node.js or React
- Go
- PHP or Ruby
- Python
- Android or iOS

**What about your test code?**
QA Mesh itself needs Python 3.11 or newer to run.
For writing tests, it works out of the box with:
- **YAML files** (no code needed)
- **Python** (`pytest` tests)
- **TypeScript** (Playwright web tests)
- **TypeScript** (Mobilewright phone tests)
- **JavaScript** (`k6` load tests)

**What if your tests use Java Selenium, Cypress, or RestAssured?**
There is no built-in bridge for those yet.
You can add a small plugin to connect them.
See Question 27 to make a plugin.

---

## 3. What do I need before I start?

You need:
- **Python 3.11 to 3.14**
- **`uv`** (a tool to install Python apps)

You only need these extra tools if you use them:
- **Web or Access checks:** Chromium browser
- **Phone tests:** `mobilecli` (no Node needed) or Node.js 20+
- **Load tests:** `k6`
- **Live web UI edit:** Node.js 20+ and `pnpm`

Check your setup with this:

```bash
uv run qamesh doctor
```

It tells you what is ready.
It also tells you what is missing.

---

## 4. How do I set it up on my own project today?

Do not delete your old tests. Keep them!

**Step 1:** Install QA Mesh.

```bash
uv pip install .
```

For web, API, and MCP extras:

```bash
uv sync --all-extras --group dev
uv run playwright install --only-shell chromium
```

**Step 2:** Go to your project folder.
Add a file named `qamesh.yaml`.

**Step 3:** Point QA Mesh to your app and old tests.

Example for an old `pytest` folder:

```yaml
version: "1"
project_name: "my-app"
environment: "qa"

engines:
  api:
    enabled: true
    options:
      mode: "pytest"
      base_url: "https://qa.myapp.com"
      pytest_paths: ["tests_api"]

  playwright:
    enabled: true
    options:
      mode: "pytest"
      base_url: "https://qa.myapp.com"
      pytest_paths: ["tests_web"]
```

Example for an old TypeScript Playwright folder:

```yaml
engines:
  playwright:
    enabled: true
    options:
      mode: "ts_bridge"
      ts_project_dir: "."
```

Example for an old TypeScript Mobilewright folder:

```yaml
engines:
  mobile:
    enabled: true
    options:
      mode: "ts_bridge"
      ts_project_dir: "./mobile-e2e"
      mobilewright_config: "mobilewright.config.ts"
```

**Step 4:** Check your file for typos.

```bash
uv run qamesh validate-config --config qamesh.yaml
```

**Step 5:** Run it!

```bash
uv run qamesh run
```

---

## 5. How do I set it up for a brand-new project?

Start small. Add one test first.

**Step 1:** Make a new folder and install QA Mesh (see Question 4).

**Step 2:** Create `qamesh.yaml` in your new folder:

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

**Step 3:** Run your first test.

```bash
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

**Step 4:** Open `.qamesh/report.html` in your web browser.

---

## 6. How do I run my tests?

Run all engines that are turned on:

```bash
uv run qamesh run
```

Run only some engines:

```bash
uv run qamesh run --engine api --engine playwright
```

Add a suite name (good for releases):

```bash
uv run qamesh run --suite release-gate
```

Run only tests whose name has a word:

```bash
uv run qamesh run --engine playwright --filter checkout
```

See the browser on screen while it runs:

```bash
uv run qamesh run --engine playwright --option playwright.headless=false
```

See past runs:

```bash
uv run qamesh runs list
uv run qamesh runs show <run_id>
```

---

## 7. How do I test my web app?

Put steps right in `qamesh.yaml`:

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
        - name: "buy_item"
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
              text: "confirmed"
            - action: "assert_no_console_errors"
```

You can also use `pytest` with `qamesh_page`.
QA Mesh saves screenshots and traces for you.

---

## 8. How do I test my API?

You can make one call, grab a value, and use it in the next call:

```yaml
engines:
  api:
    enabled: true
    options:
      mode: "httpx"
      base_url: "http://127.0.0.1:8090"
      requests:
        - name: "make_order"
          method: "POST"
          url: "/api/orders"
          json:
            item_id: "sku-router-1"
            qty: 1
          expected_status: 201
          extract:
            order_id: "order_id"
        - name: "get_order"
          method: "GET"
          url: "/api/orders/{order_id}"
          expected_status: 200
          expected_json_paths:
            status: "confirmed"
```

Or use `pytest` with the `qamesh_httpx_client` fixture.
It hides secrets and adds trace IDs for you.

---

## 9. How do I test my mobile app (Android / iOS)?

Use the `mobile` engine.
Start `mobilecli` on your machine first (or set `auto_start_daemon: true`).
List your phones in `device_profiles`.
QA Mesh locks each phone so two tests do not clash.

Run one phone profile:

```bash
uv run qamesh run --engine mobile --option 'mobile.target_profiles=["pixel_android"]'
```

It supports taps, swipes, typing, app launch, checks, screenshots, and UI trees.
If `scenarios` is empty, it lists the phones it sees.

---

## 10. How do I run load tests?

Use the `k6` engine.
Point to your `.js` script file.
Set pass/fail speed rules:

```yaml
engines:
  k6:
    enabled: true
    options:
      base_url: "http://127.0.0.1:8090"
      profiles:
        - name: "smoke_load"
          script_path: "k6/smoke.js"
          vus: 5
          duration: "5s"
          thresholds:
            - metric: "http_req_duration_p95"
              op: "lte"
              target: 300.0
            - metric: "http_req_failed_rate"
              op: "lte"
              target: 0.01
```

If speed is too slow, the test fails.

---

## 11. How do I check accessibility (WCAG)?

Use the `accessibility` engine with `mode: "playwright_axe"`.
It checks web rules on desktop and phone sizes.
It also checks layout bugs:
- Items that sit on top of each other (`overlap`)
- Cut-off text (`clipping`)
- Small tap buttons (`touch_target`)
- Right-to-left layout (`rtl`)

If `axe-core` is not installed, it uses its own built-in checker.

---

## 12. How do I test AI apps and chat bots?

Use the `evals` engine.
You do **not** need an AI key for basic checks (`mode: "deterministic"`).
It checks word match and if the answer uses your source text.
It can also read reports from DeepEval, Ragas, and Promptfoo.

---

## 13. How do I make a test report?

QA Mesh saves every run in `.qamesh/qamesh.db`.
You can make **4 kinds** of reports from it.

**1. One HTML file (best to email or save in CI):**

```bash
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

Or from an old run:

```bash
uv run qamesh runs report <run_id> --format html --output .qamesh/report.html
```

Or with the last 30 runs inside one file:

```bash
uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html
```

You can double-click this file. No server is needed.

**2. Live web view:**

```bash
uv run qamesh report serve --port 8780
```

**3. Folder bundle (HTML + JSON + files):**

```bash
uv run qamesh report export --out .qamesh/report-bundle
```

**4. Text, Markdown, or JSON (for PRs and scripts):**

```bash
uv run qamesh runs report <run_id> --format text
uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md
uv run qamesh runs report <run_id> --format json --output summary.json
```

---

## 14. How do I set up the report for my project needs?

**What you CAN set today (no code change):**
- **Project name:** Set `project_name` in `qamesh.yaml`.
- **Stage name:** Set `environment` (like `dev`, `qa`, `staging`).
- **Format:** Pick `html`, `markdown`, `json`, or `text`.
- **File path:** Pick any output path with `--report-out` or `--out`.
- **Run history size:** Set `--limit` (for example `--limit 10`).
- **Which tests show up:** Use `--engine` and `--filter`.
- **Where alerts go:** Set Slack, Teams, Jira, or GitHub (see Question 20).
- **Safe remote access:** Use `--allowed-host` and `--auth-token` with `report serve`.

**What you can NOT set in `qamesh.yaml` today:**
- Custom company logo
- Custom colors or theme
- Custom columns or hidden tabs
- Custom PDF export

`qamesh.yaml` only allows known keys. Extra keys cause an error.

**How to build a custom report today:**
1. Export JSON:
   ```bash
   uv run qamesh runs report <run_id> --format json --output summary.json
   ```
2. Read `summary.json` in your own script to make PDF, Excel, or custom HTML.
3. Or change `src/qamesh/core/reporting/templates/standalone_report.html` if you fork the tool.

---

## 15. How do I read the report?

Both the HTML file and live web view have **5 parts**:
1. **Overview:** Pass/fail count, speed, past trend chart, and grouped bugs.
2. **Suites:** Tree of all tests. Click a test to see errors, HTTP calls, logs, and screenshots.
3. **Trace & Timeline:** Shows which tests ran at the same time and links clicks to API calls.
4. **Domain Insights:** Special cards for phone matrix, WCAG, `k6` speed, AI scores, and explore drafts.
5. **Run Compare:** Side-by-side diff of two runs (new fails, fixes, and slower tests).

---

## 16. How do I find flaky tests?

A flaky test passes one time and fails the next.
Find them across recent runs:

```bash
uv run qamesh runs flakes --limit 30
```

It counts how many times each test flipped between pass and fail.

---

## 17. How do I run only tests for changed code?

Ask QA Mesh to rank tests by risk:

```bash
uv run qamesh plan risk --changed src/checkout.py
```

This helps big suites run faster.

---

## 18. How do I compare two runs (old vs new)?

Open your HTML report or live web view.
Go to **Run Compare**.
Pick Run A (old) and Run B (new).
It shows:
- **New fails** (Pass → Fail)
- **Fixes** (Fail → Pass)
- **Added or removed tests**
- **Slower tests** (more than 200 ms slower)

---

## 19. How do I link a web click to an API call?

QA Mesh creates one trace ID per run.
It adds a `traceparent` header to web, phone, API, and `k6` calls.

To link two separate runs, pass the same 32-hex ID:

```bash
uv run qamesh run --engine api --trace-id 11111111222222223333333344444444
uv run qamesh run --engine mobile --trace-id 11111111222222223333333344444444
```

Then view the link:

```bash
uv run qamesh runs trace 11111111222222223333333344444444
```

---

## 20. How do I send reports to Slack, Teams, Jira, or GitHub?

Turn on alerts under `notifiers:` in `qamesh.yaml`.
Each notifier supports `notify_on`:
- `always` — send every time
- `on_failure` — send only when tests fail
- `on_error` — send only on tool errors

What each one does:
- **Slack:** Sends a card to your webhook URL.
- **MS Teams:** Sends a card to your webhook URL.
- **Jira:** Opens a bug. It uses an error label so it does **not** make duplicate bugs.
- **GitHub:** Posts one PR comment and updates it each run.

Check which notifiers exist:

```bash
uv run qamesh notifiers list
```

---

## 21. How do I run QA Mesh in CI/CD (GitHub Actions, Jenkins, GitLab)?

Use the exit code to pass or fail your build:
- `0` = All passed (or warned/skipped)
- `1` = A test failed (or speed limit failed)
- `2` = Bad config or tool error
- `130` = Stopped by user (`Ctrl+C` or `SIGTERM`)

Save `.qamesh/report.html` as a build artifact so your team can open it.
Save `PR_SUMMARY.md` to post in your pull request.

---

## 22. Are my passwords and API keys safe?

Yes.
QA Mesh scans logs, HTTP headers, errors, and file paths.
It replaces secrets (like tokens, passwords, and `Bearer` keys) with `***REDACTED***`.
It does this before saving to SQLite or reports.

Still, do not commit real keys into `qamesh.yaml`. Use environment variables in CI.

---

## 23. What if a test hangs or crashes?

- Press `Ctrl+C` to stop cleanly. QA Mesh saves what ran so far.
- Set `default_timeout_seconds` under `execution:` in `qamesh.yaml`.
- For stuck engines, set `worker_isolation: process` in `execution:` to run each engine in its own process.
- If a past run stays stuck as `running`, run:

```bash
uv run qamesh runs recover
```

---

## 24. What about self-healing tests?

The `explore` engine can look at a broken locator and suggest a new one.
It **never** hides the real failure.
It saves a draft proposal.
A human must review and approve it before any test file changes:

```bash
uv run qamesh explore approve <proposal_file>
```

Old files are backed up in `.qamesh/healing-backups/`.

---

## 25. Do I need an AI API key to use QA Mesh?

**No.**
Core QA Mesh runs with **zero** AI keys.
Running tests, saving data, and making HTML reports all work offline.

---

## 26. Can I use my IDE AI helper with QA Mesh?

Yes. Install the `mcp` extra and run:

```bash
uv run qamesh mcp serve
```

Pick a safety mode in `qamesh.yaml`:
- `read_only` — look at results and trends only
- `execute` — run tests and make reports
- `author` — also write draft tests in test folders

---

## 27. Can I build my own engine or alert plugin?

Yes. Run this command to create a starter folder:

```bash
uv run qamesh plugin scaffold my_probe --kind both --out ./plugins
```

This is the best way to add a tool like Java Selenium or a custom chat app.

---

## 28. Where are my test data and files saved?

By default:
- **Database:** `.qamesh/qamesh.db` (SQLite file)
- **Screenshots, logs, traces:** `.qamesh/artifacts/<run_id>/<engine>/`

You can change both paths in `qamesh.yaml` or with:
- `QAMESH_DB_PATH`
- `QAMESH_ARTIFACTS_DIR`
- `QAMESH_PROJECT`
- `QAMESH_ENV`

---

## 29. How do I fix common setup errors fast?

1. Run `uv run qamesh doctor` to spot missing tools.
2. Run `uv run qamesh validate-config --config qamesh.yaml` to catch bad YAML keys.
3. Run `uv run qamesh engines list` to see loaded engines.
4. Check if exit code is `1` (app bug / test fail) or `2` (setup / config issue).

---

## 30. What can I try right now in 10 seconds?

Run the built-in store demo:

```bash
uv run python examples/storefront-qa/run_demo.py --export-report
```

Then open `examples/storefront-qa/.qamesh/report-bundle/report.html` in your browser.
