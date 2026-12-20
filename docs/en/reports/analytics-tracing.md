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

Every run generates a 32-hex W3C `trace_id` and per-event `span_id`, automatically propagating `traceparent` headers across Playwright, Mobilewright, HTTPX/`pytest`, and `k6`.

To correlate **separate** runs or processes under the same trace:

```bash
uv run qamesh run --engine api --trace-id 11111111222222223333333344444444
uv run qamesh run --engine mobile --trace-id 11111111222222223333333344444444
uv run qamesh runs trace 11111111222222223333333344444444
```
