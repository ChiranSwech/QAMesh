"""Offline contracts for Xray and TestRail result mapping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from qamesh.core.contracts.notifier import NotificationPayload
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
)
from qamesh.core.plugins import PluginRegistry
from qamesh.notifiers.testrail import TestRailCredentials as TRCredentials
from qamesh.notifiers.testrail import (
    TestRailNotifier,
    TestRailNotifierPlugin,
    build_testrail_results,
    create_testrail_run,
)
from qamesh.notifiers.testrail import TestRailNotifierOptions as TRNotifierOptions
from qamesh.notifiers.xray import (
    XrayNotifier,
    XrayNotifierOptions,
    XrayNotifierPlugin,
    build_xray_execution_payload,
)


def _event(
    *,
    status: EventStatus,
    attempt: int,
    metadata: dict[str, Any],
    test_case: str = "checkout::test_payment",
) -> EventSchemaV1:
    started = datetime(2026, 12, 20, 10, 0, tzinfo=UTC) + timedelta(seconds=attempt)
    failed = status in {EventStatus.FAILED, EventStatus.ERROR}
    return EventSchemaV1(
        run_id="tm-run-1",
        trace_id="a" * 32,
        engine_name="selenium",
        layer=LayerType.WEB,
        suite_name="checkout",
        test_case=test_case,
        status=status,
        started_at=started,
        ended_at=started + timedelta(milliseconds=250),
        duration_ms=250,
        error=(
            ExecutionError(error_type="AssertionError", message="payment failed")
            if failed
            else None
        ),
        metadata={"attempt": attempt, **metadata},
    )


def _payload(
    events: list[EventSchemaV1], config: dict[str, Any] | None = None
) -> NotificationPayload:
    started = min((event.started_at for event in events), default=datetime.now(UTC))
    ended = max((event.ended_at for event in events), default=started)
    return NotificationPayload(
        run=RunRecord(
            run_id="tm-run-1",
            project_name="storefront",
            environment="ci",
            status=RunStatus.FAILED,
            trace_id="a" * 32,
            started_at=started,
            ended_at=ended,
            total_events=len(events),
            failed_events=sum(event.status == EventStatus.FAILED for event in events),
        ),
        events=tuple(events),
        config=config or {},
    )


def test_xray_payload_uses_last_attempt_and_explicit_test_key() -> None:
    first = _event(status=EventStatus.FAILED, attempt=1, metadata={"xray_test_key": "STORE-102"})
    second = _event(status=EventStatus.PASSED, attempt=2, metadata={"xray_test_key": "STORE-102"})
    opts = XrayNotifierOptions(
        client_id="id",
        client_secret="secret",
        project_key="STORE",
        test_plan_key="STORE-10",
    )

    result = build_xray_execution_payload(_payload([first, second]), opts)

    assert result["info"]["testPlanKey"] == "STORE-10"
    assert len(result["tests"]) == 1
    assert result["tests"][0]["testKey"] == "STORE-102"
    assert result["tests"][0]["status"] == "PASSED"
    assert "Final of 2 attempts" in result["tests"][0]["comment"]


def test_test_id_mapping_and_strict_mapping_guard() -> None:
    event = _event(status=EventStatus.PASSED, attempt=1, metadata={"test_id": "qa-payment"})
    opts = TRNotifierOptions(
        base_url="https://testrail.example",
        username="qa@example.com",
        api_key="secret",
        run_id=42,
        case_id_map={"qa-payment": 102},
    )

    result = build_testrail_results(_payload([event]), opts)

    assert result[0]["case_id"] == 102
    assert result[0]["status_id"] == 1
    assert result[0]["elapsed"] == "1s"
    with pytest.raises(ValueError, match="lack test-management IDs"):
        build_testrail_results(
            _payload([_event(status=EventStatus.PASSED, attempt=1, metadata={})]),
            opts,
        )


def test_xray_notifier_authenticates_then_uploads(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append((method, url, kwargs))
        return (200, "xray-jwt") if url.endswith("/authenticate") else (200, {"ok": True})

    monkeypatch.setattr("qamesh.notifiers.xray.request_json", fake_request)
    event = _event(status=EventStatus.PASSED, attempt=1, metadata={"xray_test_key": "STORE-102"})
    config = {
        "client_id": "id",
        "client_secret": "secret",
        "project_key": "STORE",
        "test_execution_key": "STORE-900",
    }

    XrayNotifier().notify(_payload([event], config))

    assert len(calls) == 2
    assert calls[1][1].endswith("/api/v2/import/execution")
    assert calls[1][2]["headers"]["Authorization"] == "Bearer xray-jwt"
    assert calls[1][2]["payload"]["testExecutionKey"] == "STORE-900"


def test_testrail_notifier_batches_results(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append((url, kwargs["payload"]))
        return 200, {"ok": True}

    monkeypatch.setattr("qamesh.notifiers.testrail.request_json", fake_request)
    events = [
        _event(
            status=EventStatus.PASSED,
            attempt=1,
            metadata={"testrail_case_id": str(case_id)},
            test_case=f"checkout::case-{case_id}",
        )
        for case_id in (102, 103)
    ]
    config = {
        "base_url": "https://testrail.example",
        "username": "qa@example.com",
        "api_key": "secret",
        "run_id": 42,
        "max_results_per_request": 1,
    }

    TestRailNotifier().notify(_payload(events, config))

    assert len(calls) == 2
    assert all(url.endswith("/index.php?/api/v2/add_results_for_cases/42") for url, _ in calls)
    assert [body["results"][0]["case_id"] for _, body in calls] == [102, 103]


def test_create_testrail_run_selects_only_mapped_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append((method, url, kwargs))
        return 200, {"id": 88}

    monkeypatch.setattr("qamesh.notifiers.testrail.request_json", fake_request)
    credentials = TRCredentials(
        base_url="https://testrail.example",
        username="qa@example.com",
        api_key="secret",
    )

    run_id = create_testrail_run(
        credentials,
        project_id=3,
        suite_id=7,
        name="QAMesh storefront run",
        description="QAMesh trace r1",
        case_ids=[103, 102, 103],
    )

    assert run_id == 88
    assert calls[0][0] == "POST"
    assert calls[0][1].endswith("/index.php?/api/v2/add_run/3")
    assert calls[0][2]["payload"] == {
        "suite_id": 7,
        "name": "QAMesh storefront run",
        "description": "QAMesh trace r1",
        "include_all": False,
        "case_ids": [102, 103],
    }


def test_create_testrail_run_rejects_empty_case_selection_before_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_request(*args: Any, **kwargs: Any) -> tuple[int, Any]:
        raise AssertionError("HTTP request must not be sent for an empty case selection")

    monkeypatch.setattr("qamesh.notifiers.testrail.request_json", fail_request)
    credentials = TRCredentials(
        base_url="https://testrail.example",
        username="qa@example.com",
        api_key="secret",
    )

    with pytest.raises(ValueError, match="requires positive mapped case IDs"):
        create_testrail_run(
            credentials,
            project_id=3,
            suite_id=7,
            name="QAMesh storefront run",
            description="QAMesh trace r1",
            case_ids=[],
        )


def test_test_management_plugins_register_through_the_public_contract() -> None:
    registry = PluginRegistry()
    registry.register_plugin(XrayNotifierPlugin(), name="xray")
    registry.register_plugin(TestRailNotifierPlugin(), name="testrail")

    assert {item.name for item in registry.list_notifiers()} == {"testrail", "xray"}
