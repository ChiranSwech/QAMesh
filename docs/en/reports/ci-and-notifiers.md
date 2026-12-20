# CI/CD & Notifiers

## Exit Codes

QAMesh uses standard CI exit codes:

| Code | Meaning |
| :--- | :--- |
| `0` | Passed (`passed` / `warn` / `skipped`) |
| `1` | Test assertion or SLA threshold failure |
| `2` | Config, validation, or engine runtime error |
| `130` | Interrupted by `SIGINT` (`Ctrl+C`) or `SIGTERM` |

## Example GitHub Actions Step

```yaml
- name: Run QAMesh suite
  run: uv run qamesh run --report-format html --report-out .qamesh/report.html

- name: Upload HTML report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: qamesh-report
    path: .qamesh/report.html
```

## Notifiers (`qamesh.notifiers`)

Configure post-run notifications under `notifiers:` in `qamesh.yaml`. Every notifier supports `notify_on: always | on_failure | on_error`.

| Notifier | Key Options | Behavior |
| :--- | :--- | :--- |
| `slack` | `webhook_url`, `notify_on` | Posts Block Kit summary cards |
| `teams` | `webhook_url`, `notify_on` | Posts MS Teams Adaptive Cards v1.4 |
| `jira` | `project_key`, `email` + `api_token` (or `bearer_token`), `notify_on` | Creates issues deduplicated by `error_fingerprint` label |
| `github` | `token`, `notify_on` | Maintains a sticky PR summary comment |

List registered notifiers:

```bash
uv run qamesh notifiers list
```

!!! warning "Keep secrets out of git"
    Do not commit real tokens or webhook URLs to `qamesh.yaml`. Secret values are automatically redacted as `***REDACTED***` in logs, SQLite, and reports.
