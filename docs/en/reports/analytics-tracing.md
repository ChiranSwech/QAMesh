# Flakiness, Risk & Tracing

## Flakiness Analysis

Separate explicit same-run retry instability from revision movement, fixes, and regressions:

```bash
uv run qamesh runs flakes --limit 30
```

Runs started in GitHub Actions, GitLab CI, and Azure Pipelines record available commit, branch,
build, shard, and retry identity. QAMesh calls a result `flaky` when recorded attempts for the same
test in one run contain both pass and fail/error outcomes. Cross-revision movement is reported as
`fixed`, `regressed`, or mixed history. When identity is missing, the report says
`insufficient_history`; it does not count ordinary transitions as flakes.

## Risk-Based Test Selection

Rank and select tests relevant to changed files and historical risk:

```bash
uv run qamesh plan risk --changed src/checkout.py --changed examples/storefront-qa/app.py
```

To define a direct path-to-test relationship, keep a map with your project and pass it explicitly:

```yaml
schema_version: "1"
rules:
  - path_glob: "src/payments/**"
    test_ids:
      - "playwright::web::checkout::test_submit_order"
    source: explicit_mapping
    rationale: "Payment service changes can affect checkout submission."
```

Then run `qamesh plan risk --changed src/payments/ledger.py --impact-map qamesh-impact.yaml`.
Name-token matches remain labelled as hints. The displayed score is an uncalibrated rank, not a
probability of failure or direct code impact.

## Large Run Event Views

The live dashboard requests 100 events at a time from the SQLite API. Its cursor pages support
status, layer, engine, tag, owner, priority, module, feature, and text filters in the database.
Run-wide totals and summary reports remain available while the event table, evidence excerpts, and
event charts use the currently loaded page. Opening a run does not eagerly load its full trace.
Flakiness history is read in cursor pages without loading evidence, and the overview returns full
classification totals with the 200 highest-priority test insights.

Static dashboard bundles remain offline-capable and include their full selected run data. Their
event table renders 100 rows at a time, while each selected run's event JSON is loaded as a whole.
Single-file HTML reports also include full event detail by default. Add `--event-limit 1000` to
`qamesh report export --single-file` to cap embedded event and trace details per run while keeping
run summaries complete. The report identifies the included subset. Use the live dashboard when
interactive access to full large-run detail is needed.

## Cross-Layer W3C Trace Correlation

Every run generates a 32-hex W3C `trace_id` and per-event `span_id`. QAMesh injects a W3C `traceparent` into supported outbound requests in Playwright, Mobilewright, HTTPX/`pytest`, and `k6`. This confirms what QAMesh sent; it does not by itself prove that a backend received or propagated the context. Cross-service correlation requires the target service and any intermediaries to accept and propagate or echo the header. Reports show `MATCH` when a returned or recorded trace context matches.

### Verify backend correlation

1. Enable trace propagation in the relevant QAMesh engine and allow the target origin where origin filtering is configured.
2. Run one request and confirm the outgoing request contains the expected `traceparent` in QAMesh evidence or service ingress logs.
3. Confirm the service or downstream telemetry returns/records the same trace ID, then inspect `qamesh runs trace <trace-id>` for a `MATCH` badge. An injected header alone is not an end-to-end match.

To correlate **separate** runs or processes under the same trace:

```bash
uv run qamesh run --engine api --trace-id 11111111222222223333333344444444
uv run qamesh run --engine mobile --trace-id 11111111222222223333333344444444
uv run qamesh runs trace 11111111222222223333333344444444
```
