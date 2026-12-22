"""Bounded flakiness-history loading and ranked insight output."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from qamesh.core.events import EventSchemaV1, EventStatus, LayerType, RunRecord, RunStatus
from qamesh.core.reporting.analytics import analyze_flakiness, compute_flakiness_from_events
from qamesh.core.storage import SQLiteStore


def test_flakiness_uses_event_pages_and_caps_insight_payload(
    tmp_path: Path,
    monkeypatch,
) -> None:
    run_id = "large-flakiness-run"
    trace_id = "11111111222222223333333344444444"
    started = datetime.now(UTC)
    count = 1_005
    run = RunRecord(
        run_id=run_id,
        project_name="flakiness-streaming",
        environment="test",
        engines=["dummy"],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        started_at=started,
        ended_at=started + timedelta(seconds=count),
        total_events=count,
        passed_events=count,
    )
    events = [
        EventSchemaV1(
            run_id=run_id,
            trace_id=trace_id,
            engine_name="dummy",
            layer=LayerType.CORE,
            suite_name="streaming-suite",
            test_case=f"test_case_{index:04d}",
            status=EventStatus.PASSED,
            started_at=started + timedelta(seconds=index),
            ended_at=started + timedelta(seconds=index, milliseconds=1),
            duration_ms=1,
        )
        for index in range(count)
    ]
    store = SQLiteStore(tmp_path / "flakiness-streaming.sqlite")
    store.initialize()
    store.create_run(run)
    store.save_events(events)

    page_calls: list[dict[str, object]] = []
    original_page = store.list_events_page

    def tracked_page(run_key: str, **kwargs):
        page_calls.append(kwargs)
        return original_page(run_key, **kwargs)

    def reject_unbounded_read(_run_key: str):
        raise AssertionError("flakiness analysis requested a whole-run event list")

    monkeypatch.setattr(store, "list_events_page", tracked_page)
    monkeypatch.setattr(store, "list_events", reject_unbounded_read)
    try:
        report = analyze_flakiness(store, limit=1, insights_limit=100)
    finally:
        store.close()

    assert len(page_calls) == 2
    assert all(call["include_total"] is False for call in page_calls)
    assert all(call["include_evidence"] is False for call in page_calls)
    assert report.total_unique_tests == count
    assert report.insufficient_history_tests == count
    assert report.insights_limit == 100
    assert report.insights_truncated is True
    assert len(report.insights) == 100


def test_flakiness_pages_preserve_retry_order_when_timestamps_tie(tmp_path: Path) -> None:
    run_id = "retry-order-run"
    trace_id = "11111111222222223333333344444444"
    started = datetime.now(UTC)
    run = RunRecord(
        run_id=run_id,
        project_name="flakiness-streaming",
        environment="test",
        engines=["dummy"],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        started_at=started,
        ended_at=started + timedelta(seconds=1),
        total_events=2,
        passed_events=1,
        failed_events=1,
    )
    first_attempt = EventSchemaV1(
        event_id="z-first-attempt",
        run_id=run_id,
        trace_id=trace_id,
        engine_name="dummy",
        layer=LayerType.CORE,
        suite_name="retry-suite",
        test_case="test_retry_order",
        status=EventStatus.FAILED,
        started_at=started,
        ended_at=started + timedelta(milliseconds=1),
        duration_ms=1,
        retry_attempt=1,
        metadata={"revision": "rev-1"},
    )
    second_attempt = EventSchemaV1(
        event_id="a-second-attempt",
        run_id=run_id,
        trace_id=trace_id,
        engine_name="dummy",
        layer=LayerType.CORE,
        suite_name="retry-suite",
        test_case="test_retry_order",
        status=EventStatus.PASSED,
        started_at=started,
        ended_at=started + timedelta(milliseconds=2),
        duration_ms=2,
        retry_attempt=2,
        metadata={"revision": "rev-1"},
    )
    store = SQLiteStore(tmp_path / "retry-order.sqlite")
    store.initialize()
    store.create_run(run)
    store.save_events((first_attempt, second_attempt))
    first_page = store.list_events_page(run_id, limit=1, order_retries=True)
    second_page = store.list_events_page(
        run_id,
        limit=1,
        cursor=first_page.next_cursor,
        order_retries=True,
    )
    assert first_page.items[0].retry_attempt == 1
    assert second_page.items[0].retry_attempt == 2

    try:
        streamed = analyze_flakiness(store, limit=1)
    finally:
        store.close()
    direct = compute_flakiness_from_events(
        (first_attempt, second_attempt),
        run_order={run_id: 0},
    )
    assert streamed.insights[0].classification == direct.insights[0].classification == "flaky"
    assert streamed.insights[0].history == direct.insights[0].history
