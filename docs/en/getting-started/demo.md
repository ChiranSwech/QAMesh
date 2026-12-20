# Run the 10-Second Demo

QAMesh includes a full runnable demo storefront workspace in `examples/storefront-qa/` with an HTTP UI, REST API, `playwright`, `api`, `accessibility`, `k6`, `evals`, `explore`, and `pytest` suites.

## Run It

```bash
uv run python examples/storefront-qa/run_demo.py --export-report
```

## Inspect the Report

Open the generated standalone HTML report directly in any browser:

```text
examples/storefront-qa/.qamesh/report-bundle/report.html
```

You will see:

- Release health KPI strip and status breakdown charts
- Inline web screenshots and redacted HTTP request/response exchanges
- W3C `trace_id` correlation swimlanes across layers
- Domain insight cards for Accessibility, Performance, and AI Evals
