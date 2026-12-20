"""Shared HTTP delivery, trigger gating, and run-summary helpers for QAMesh notifiers."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Literal

from qamesh.core.config import redact_secrets, redact_text
from qamesh.core.contracts.notifier import NotificationPayload
from qamesh.core.events.redaction import redact_path
from qamesh.core.events.schema_v1 import EventSchemaV1, EventStatus, RunRecord, RunStatus

NotifierTrigger = Literal["always", "on_failure", "on_error"]


class NotifierDeliveryError(RuntimeError):
    """Raised when sending a notification payload to an external endpoint fails."""


def should_notify(run: RunRecord, notify_on: NotifierTrigger) -> bool:
    """Evaluate whether a post-run notification should dispatch under notify_on policy."""
    if notify_on == "always":
        return True
    if notify_on == "on_error":
        return run.status == RunStatus.ERROR
    return run.status in {RunStatus.FAILED, RunStatus.ERROR, RunStatus.INTERRUPTED}


def request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload: Any | None = None,
    timeout_seconds: float = 10.0,
) -> tuple[int, Any]:
    """Send an HTTP JSON request using Python stdlib urllib and return (status, parsed_body)."""
    req_headers = {"Accept": "application/json"}
    body_bytes: bytes | None = None
    if payload is not None:
        req_headers["Content-Type"] = "application/json; charset=utf-8"
        body_bytes = json.dumps(payload, default=str).encode("utf-8")
    if headers:
        req_headers.update(headers)

    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            status = int(resp.status)
            raw_text = resp.read().decode("utf-8", errors="replace").strip()
            if not raw_text:
                return status, None
            try:
                return status, json.loads(raw_text)
            except json.JSONDecodeError:
                return status, raw_text
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")[:500]
        safe_url = redact_text(url)
        raise NotifierDeliveryError(
            f"HTTP {exc.code} during {method.upper()} {safe_url}: {redact_secrets(raw_err)}"
        ) from exc
    except urllib.error.URLError as exc:
        safe_url = redact_text(url)
        safe_reason = redact_text(str(exc.reason))
        raise NotifierDeliveryError(
            f"Transport error during {method.upper()} {safe_url}: {safe_reason}"
        ) from exc


def extract_failure_clusters(events: Sequence[EventSchemaV1]) -> list[dict[str, Any]]:
    """Group failed and errored events deterministically by error_fingerprint."""
    grouped: dict[str, list[EventSchemaV1]] = defaultdict(list)
    for ev in events:
        if ev.status in {EventStatus.FAILED, EventStatus.ERROR}:
            fp = ev.error_fingerprint or f"unclassified-{ev.engine_name}"
            grouped[fp].append(ev)

    clusters: list[dict[str, Any]] = []
    for fp, items in grouped.items():
        first_err = next((e.error for e in items if e.error is not None), None)
        clusters.append(
            {
                "fingerprint": fp,
                "count": len(items),
                "error_type": first_err.error_type if first_err else "Failure",
                "message": first_err.message if first_err else "Test check failed",
                "engines": sorted({e.engine_name for e in items}),
                "layers": sorted({e.layer.value for e in items}),
                "test_cases": [f"{e.suite_name}::{e.test_case}" for e in items],
                "evidence_paths": sorted(
                    {redact_path(ref.path) for e in items for ref in e.evidence}
                ),
            }
        )

    clusters.sort(key=lambda item: (-int(item["count"]), str(item["fingerprint"])))
    return clusters


def summarize_run_facts(payload: NotificationPayload) -> dict[str, Any]:
    """Assemble shared run metrics and failure clusters consumed by all notifiers."""
    run = payload.run
    duration_sec = round(float(run.duration_ms or 0.0) / 1000.0, 2)
    pass_rate = (
        round((run.passed_events / run.total_events) * 100.0, 1) if run.total_events else 100.0
    )
    clusters = extract_failure_clusters(payload.events)
    return {
        "run_id": run.run_id,
        "trace_id": run.trace_id,
        "project_name": run.project_name,
        "environment": run.environment,
        "status": run.status.value.upper(),
        "raw_status": run.status.value,
        "engines": ", ".join(run.engines) or "none",
        "total": run.total_events,
        "passed": run.passed_events,
        "failed": run.failed_events,
        "skipped": run.skipped_events,
        "errors": run.error_events,
        "pass_rate": pass_rate,
        "duration_sec": duration_sec,
        "clusters": clusters,
    }
