# Performance Testing (k6)

The `k6` engine runs Grafana `k6` load profiles, injects `TRACEPARENT` and `QAMESH_TARGET_URL`, collects summary JSON + NDJSON time-series data, and evaluates SLA threshold gates.

## Prerequisite

Install the Grafana `k6` binary and make sure `k6` is on your `PATH`. Confirm with:

```bash
uv run qamesh doctor
```

## Configuration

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

## Report Metrics

When `k6` evidence is present, the report automatically activates the Performance & SLA Gates card showing `avg`, `p90`, `p95`, throughput (`RPS`), error rate, check pass %, NDJSON sample count, and pass/fail gate badges.
