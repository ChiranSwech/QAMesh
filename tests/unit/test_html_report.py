"""Unit tests for standalone self-contained HTML report rendering, redaction, and safety."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.reporting import (
    build_run_report,
    build_standalone_html_from_store,
    format_run_report_html,
)
from qamesh.core.storage import SQLiteStore

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _extract_embedded_json(html: str) -> dict[str, Any]:
    m = re.search(
        r'<script id="qamesh-report-payload" type="application/json">(.*?)</script>',
        html,
        flags=re.DOTALL,
    )
    assert m is not None
    raw = m.group(1).replace("<\\/", "</")
    parsed = json.loads(raw)
    assert isinstance(parsed, dict)
    return parsed


def test_format_run_report_html_inlines_images_redacts_secrets_and_escapes_script_tags(
    tmp_path: Path,
) -> None:
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir(parents=True)
    shot = artifacts_dir / "checkout.png"
    shot.write_bytes(_PNG_1X1)

    outside_shot = tmp_path.parent / f"outside_{tmp_path.name}.png"
    outside_shot.write_bytes(_PNG_1X1)

    net_file = artifacts_dir / "net.json"
    net_file.write_text(
        json.dumps(
            {
                "method": "GET",
                "url": "http://127.0.0.1:8080/api/orders",
                "request_headers": {"Authorization": "Bearer secret-jwt-in-network"},
                "status_code": 200,
                "api_token": "leak-key-here",
            }
        ),
        encoding="utf-8",
    )

    try:
        trace_id = new_trace_id()
        run = RunRecord(
            run_id="r_html_1",
            project_name="html-unit",
            environment="ci",
            engines=["api", "playwright"],
            status=RunStatus.FAILED,
            trace_id=trace_id,
            total_events=2,
            passed_events=1,
            failed_events=1,
        )
        ev_pass = EventSchemaV1(
            run_id=run.run_id,
            trace_id=trace_id,
            engine_name="playwright",
            layer=LayerType.WEB,
            suite_name="checkout",
            test_case="web_shot",
            status=EventStatus.PASSED,
            evidence=[
                EvidenceRef(
                    evidence_id="ev_inside",
                    kind=EvidenceKind.SCREENSHOT,
                    path=str(shot),
                    media_type="image/png",
                ),
                EvidenceRef(
                    evidence_id="ev_outside",
                    kind=EvidenceKind.SCREENSHOT,
                    path=str(outside_shot),
                    media_type="image/png",
                ),
            ],
        )
        ev_fail = EventSchemaV1(
            run_id=run.run_id,
            trace_id=trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="orders",
            test_case="api_secret_escape",
            status=EventStatus.FAILED,
            error=ExecutionError(
                error_type="AssertionError",
                message="Unexpected </script><script>alert(1)</script> Bearer inline-secret-tok",
            ),
            error_fingerprint="deadbeef12345678",
            evidence=[
                EvidenceRef(
                    evidence_id="ev_net",
                    kind=EvidenceKind.NETWORK,
                    path=str(net_file),
                    media_type="application/json",
                )
            ],
        )

        report = build_run_report(run, [ev_pass, ev_fail])
        html = format_run_report_html(
            report,
            events=[ev_pass, ev_fail],
            config_redacted={"api_token": "cfg-secret"},
            artifacts_dir=artifacts_dir,
            root_dir=tmp_path,
        )

        assert "<!doctype html>" in html.lower()
        assert "https://cdn." not in html
        assert "fonts.googleapis.com" not in html
        assert "secret-jwt-in-network" not in html
        assert "leak-key-here" not in html
        assert "inline-secret-tok" not in html
        assert "cfg-secret" not in html
        assert "***REDACTED***" in html
        assert "</script><script>alert(1)</script>" not in html

        payload = _extract_embedded_json(html)
        run_details = payload["run_details"]
        assert isinstance(run_details, dict)
        detail = run_details["r_html_1"]
        assert isinstance(detail, dict)
        urls = detail["evidence_urls"]
        assert isinstance(urls, dict)
        assert str(urls["ev_inside"]).startswith("data:image/png;base64,")
        assert "ev_outside" not in urls
    finally:
        if outside_shot.exists():
            outside_shot.unlink()


def test_build_standalone_html_from_store_multi_run_history(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "hist.db")
    store.initialize()
    try:
        t1 = new_trace_id()
        r1 = RunRecord(
            run_id="run_old",
            project_name="multi",
            engines=["dummy"],
            status=RunStatus.FAILED,
            trace_id=t1,
            total_events=1,
            failed_events=1,
        )
        r2 = RunRecord(
            run_id="run_new",
            project_name="multi",
            engines=["dummy"],
            status=RunStatus.PASSED,
            trace_id=new_trace_id(),
            total_events=1,
            passed_events=1,
        )
        store.create_run(r1)
        store.save_events(
            [
                EventSchemaV1(
                    run_id=r1.run_id,
                    trace_id=t1,
                    engine_name="dummy",
                    layer=LayerType.CORE,
                    suite_name="smoke",
                    test_case="flaky_case",
                    status=EventStatus.FAILED,
                    error=ExecutionError(error_type="Boom", message="Broken"),
                    error_fingerprint="fp112233",
                )
            ]
        )
        store.create_run(r2)
        store.save_events(
            [
                EventSchemaV1(
                    run_id=r2.run_id,
                    trace_id=r2.trace_id,
                    engine_name="dummy",
                    layer=LayerType.CORE,
                    suite_name="smoke",
                    test_case="flaky_case",
                    status=EventStatus.PASSED,
                )
            ]
        )

        html = build_standalone_html_from_store(
            store,
            project_name="multi",
            environment="staging",
            limit=10,
        )
        payload = _extract_embedded_json(html)
        runs = payload["runs"]
        assert isinstance(runs, list)
        assert len(runs) == 2
        flakiness = payload["flakiness"]
        assert isinstance(flakiness, dict)
        assert flakiness["flaky_tests"] == 0
        assert flakiness["insufficient_history_tests"] == 1
    finally:
        store.close()


def test_standalone_event_limit_keeps_full_totals_and_labels_subset(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "bounded-html.db")
    store.initialize()
    try:
        run = RunRecord(
            run_id="bounded-run",
            project_name="bounded",
            engines=["dummy"],
            status=RunStatus.PASSED,
            trace_id=new_trace_id(),
            total_events=2,
            passed_events=2,
        )
        store.create_run(run)
        store.save_events(
            [
                EventSchemaV1(
                    run_id=run.run_id,
                    trace_id=run.trace_id,
                    engine_name="dummy",
                    layer=LayerType.CORE,
                    suite_name="smoke",
                    test_case=f"test_{index}",
                    status=EventStatus.PASSED,
                )
                for index in range(2)
            ]
        )

        html = build_standalone_html_from_store(store, run_id=run.run_id, event_limit=1)
        payload = _extract_embedded_json(html)
        detail = payload["run_details"][run.run_id]
        assert len(detail["events"]) == 1
        assert detail["report"]["run"]["total_events"] == 2
        assert detail["event_export"] == {
            "total_count": 2,
            "included_count": 1,
            "truncated": True,
        }
        assert "This offline export includes" in html
        assert "eventExport.included_count" in html
        assert "eventExport.total_count" in html
        assert sum(layer["total"] for layer in detail["report"]["layers"]) == 2

        with pytest.raises(ValueError, match="between 1 and 10000"):
            build_standalone_html_from_store(store, run_id=run.run_id, event_limit=0)
    finally:
        store.close()
