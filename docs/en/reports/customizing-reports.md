# Customize Reports

## What You Can Customize Today

Without changing any source code, you can tailor reports to your project using:

| Setting | How |
| :--- | :--- |
| Project label | `project_name` in `qamesh.yaml` (or `QAMESH_PROJECT`) |
| Environment label | `environment` in `qamesh.yaml` (or `QAMESH_ENV`) |
| Report format | `--report-format html\|markdown\|json\|text` or `--format` |
| Output file / folder | `--report-out <path>` or `--out <path>` |
| History window | `--limit <N>` on `qamesh report export` |
| Scope of tests | `--engine <name>`, `--suite <name>`, `--filter <text>` |
| Alert channels | `notifiers:` for Slack, MS Teams, Jira, and GitHub PR |
| Remote security | `--allowed-host` and `--auth-token` on `qamesh report serve` |

## Current Limitations

`qamesh.yaml` uses strict validation (`extra="forbid"`). Today, it does **not** have built-in config keys for:

- Custom logos or branding colors
- Custom columns or hiding specific tabs
- Direct PDF export

## Building a Fully Custom Report

If you need a custom executive report (PDF, Excel, Confluence, or custom HTML):

1. Export structured data:

    ```bash
    uv run qamesh runs report <run_id> --format json --output summary.json
    ```

2. Read `summary.json` (or query `.qamesh/qamesh.db` directly) with your own script.
3. For forked HTML styling, edit `src/qamesh/core/reporting/templates/standalone_report.html` or the optional React UI under `dashboard/`.
