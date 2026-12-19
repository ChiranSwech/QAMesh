# FAQ (Simple Guide for QA Engineers)

This page uses short lines and plain words. It helps QA teams get started fast.

## 1. What is QAMesh?

QAMesh is one tool for many tests.
It runs web, API, phone, speed, and AI tests.
It saves all results in one file.
It builds one easy report for your team.

## 2. Does it work only for Python, or any language?

It tests apps in **any** language (Java, C#, Node, Go, PHP, Ruby, Python, Android, iOS).

QAMesh itself needs Python 3.11 or newer to run.
For writing tests, it works out of the box with:

- **YAML files** (no code needed)
- **Python** (`pytest` tests)
- **TypeScript** (Playwright web tests)
- **TypeScript** (Mobilewright phone tests)
- **JavaScript** (`k6` load tests)

For other tools like Java Selenium, Cypress, or RestAssured, add a small plugin with `qamesh plugin scaffold`.

## 3. How do I set it up on my own project today?

Do not delete your old tests. Keep them.

1. Install QAMesh (`uv pip install .` or `uv sync --all-extras --group dev`).
2. Add a `qamesh.yaml` file in your project folder.
3. Point it to your app URL and old test folders.
4. Check the file with `uv run qamesh validate-config --config qamesh.yaml`.
5. Run it with `uv run qamesh run`.

See [Setup on an Existing Project](getting-started/existing-project.md) for copy-paste examples.

## 4. How do I set it up for a brand-new project?

Start small. Add one API health check in `qamesh.yaml`. Run `uv run qamesh run --report-format html --report-out .qamesh/report.html`. Open the HTML file in your browser.

See [Start a New Project](getting-started/new-project.md).

## 5. How do I make a test report?

- **One HTML file:** `uv run qamesh run --report-format html --report-out .qamesh/report.html`
- **Multi-run HTML file:** `uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html`
- **Live web view:** `uv run qamesh report serve --port 8780`
- **Folder bundle:** `uv run qamesh report export --out .qamesh/report-bundle`
- **Text / Markdown / JSON:** `uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md`

## 6. How do I change the report for my project needs?

You can set `project_name`, `environment`, format, output path, run history `--limit`, engine/name filters, and Slack/Teams/Jira/GitHub alerts.

`qamesh.yaml` does not yet have keys for custom logos, colors, or custom columns. For a custom look, export JSON with `--format json` and build your own view.

See [Customize Reports](reports/customizing-reports.md).

## 7. Do I need an AI API key?

**No.** Core QAMesh runs with zero AI keys. Running tests, saving data, and making HTML reports all work offline.

## 8. Are my passwords and keys safe in logs and reports?

Yes. QAMesh masks secrets (tokens, passwords, `Bearer` headers, and secret paths) as `***REDACTED***` before saving to SQLite or reports.

## 9. How do I find flaky tests?

Run:

```bash
uv run qamesh runs flakes --limit 30
```

It counts how many times each test flipped between pass and fail.

## 10. How do I fix common setup errors fast?

1. Run `uv run qamesh doctor` to spot missing tools.
2. Run `uv run qamesh validate-config --config qamesh.yaml` to catch bad YAML keys.
3. Run `uv run qamesh engines list` to see loaded engines.
4. Check the exit code: `0` pass, `1` test fail, `2` setup/config error, `130` stopped by user.
