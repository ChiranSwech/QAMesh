# Flakiness, Risk & Tracing

## Flakiness Analysis

Detect tests that flip between pass, fail, and error across recent runs:

```bash
uv run qamesh runs flakes --limit 30
```

## Risk-Based Test Selection

Rank and select tests relevant to changed files and historical risk:

```bash
uv run qamesh plan risk --changed src/checkout.py --changed examples/storefront-qa/app.py
```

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
