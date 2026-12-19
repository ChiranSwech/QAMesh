# Built-in `pytest` Fixtures

When `api` or `playwright` runs with `mode: "pytest"`, QAMesh automatically loads `qamesh.engines.pytest_plugin`.

| Fixture | Purpose |
| :--- | :--- |
| `qamesh_base_url` | Configured target base URL |
| `qamesh_httpx_client` | HTTPX client with automatic `traceparent` headers and secret redaction |
| `qamesh_page` | Playwright `Page` wired to QAMesh screenshots, traces, and logs |
| `qamesh_browser_context` | Underlying Playwright browser context |
| `qamesh_audit_accessibility` | Runs in-session WCAG + DOM geometry checks on a live page |
| `qamesh_run_id` | Current run ID |
| `qamesh_trace_id` | Current 32-hex W3C `trace_id` |
| `qamesh_span_id` | Current test `span_id` |
| `qamesh_traceparent` | Formatted W3C `traceparent` header value |
| `qamesh_trace_headers` | Dict of trace headers ready to pass to HTTP clients |
| `qamesh_artifacts_dir` | Run/engine artifact directory path |
