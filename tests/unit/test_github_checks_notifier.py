"""Offline contracts for GitHub Checks notifier payloads and delivery."""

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
from qamesh.notifiers.github_checks import (
    GitHubChecksNotifier,
    GitHubChecksNotifierOptions,
    GitHubChecksNotifierPlugin,
    build_github_check_payload,
)


def _payload(
    *,
    status: RunStatus,
    events: tuple[EventSchemaV1, ...],
    config: dict[str, Any] | None = None,
) -> NotificationPayload:
    started = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    return NotificationPayload(
        run=RunRecord(
            run_id="github-check-run-1",
            project_name="storefront",
            environment="ci",
            engines=["cypress"],
            status=status,
            trace_id="a" * 32,
            started_at=started,
            ended_at=started + timedelta(seconds=2),
            duration_ms=2000,
            total_events=len(events),
            passed_events=sum(event.status == EventStatus.PASSED for event in events),
            failed_events=sum(event.status == EventStatus.FAILED for event in events),
            error_events=sum(event.status == EventStatus.ERROR for event in events),
        ),
        events=events,
        config=config or {},
    )


def _event(
    *,
    status: EventStatus = EventStatus.FAILED,
    metadata: dict[str, Any] | None = None,
) -> EventSchemaV1:
    started = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    return EventSchemaV1(
        run_id="github-check-run-1",
        trace_id="a" * 32,
        engine_name="cypress",
        layer=LayerType.WEB,
        suite_name="checkout",
        test_case="payment::declined card",
        status=status,
        started_at=started,
        ended_at=started + timedelta(milliseconds=200),
        duration_ms=200,
        error=(
            ExecutionError(error_type="AssertionError", message="expected approved payment")
            if status in {EventStatus.FAILED, EventStatus.ERROR}
            else None
        ),
        metadata=metadata or {},
    )


def test_github_check_payload_maps_status_and_safe_source_annotation() -> None:
    event = _event(
        metadata={"file_path": "tests/checkout.spec.ts", "start_line": 12, "end_line": 14}
    )
    payload = _payload(status=RunStatus.FAILED, events=(event,))
    options = GitHubChecksNotifierOptions(
        repository="acme/storefront",
        head_sha="b" * 40,
        token="app-installation-token",
    )

    result = build_github_check_payload(payload, options)

    assert result["name"] == "QAMesh Quality Gate"
    assert "head_sha" not in result
    assert result["external_id"] == payload.run.run_id
    assert result["status"] == "completed"
    assert result["conclusion"] == "failure"
    assert result["output"]["annotations"] == [
        {
            "path": "tests/checkout.spec.ts",
            "start_line": 12,
            "end_line": 14,
            "annotation_level": "failure",
            "title": "checkout::payment::declined card",
            "message": "AssertionError: expected approved payment",
        }
    ]


def test_github_check_notifier_creates_check_run_with_app_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append((method, url, kwargs))
        return 201, {"id": 445}

    monkeypatch.setattr("qamesh.notifiers.github_checks.request_json", fake_request)
    event = _event(metadata={"file_path": "tests/checkout.spec.ts", "line": 12})
    config = {
        "repository": "acme/storefront",
        "head_sha": "b" * 40,
        "token": "app-installation-token",
    }

    GitHubChecksNotifier().notify(_payload(status=RunStatus.FAILED, events=(event,), config=config))

    assert len(calls) == 1
    method, url, kwargs = calls[0]
    assert method == "POST"
    assert url.endswith("/repos/acme/storefront/check-runs")
    assert kwargs["headers"]["Authorization"] == "Bearer app-installation-token"
    assert kwargs["headers"]["X-GitHub-Api-Version"] == "2022-11-28"
    assert kwargs["payload"]["conclusion"] == "failure"
    assert kwargs["payload"]["head_sha"] == "b" * 40


def test_github_checks_resolve_action_environment_and_respect_notify_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_request(method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        calls.append(kwargs)
        return 201, {"id": 445}

    monkeypatch.setattr("qamesh.notifiers.github_checks.request_json", fake_request)
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/storefront")
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    monkeypatch.setenv("GITHUB_TOKEN", "installation-token")
    config = {"notify_on": "on_failure"}
    notifier = GitHubChecksNotifier()

    notifier.notify(_payload(status=RunStatus.PASSED, events=(), config=config))
    assert calls == []

    notifier.notify(_payload(status=RunStatus.FAILED, events=(), config=config))
    assert len(calls) == 1
    assert calls[0]["payload"]["head_sha"] == "c" * 40
    assert calls[0]["headers"]["Authorization"] == "Bearer installation-token"


def test_github_checks_skip_absolute_source_paths_and_cap_annotations() -> None:
    invalid_event = _event(metadata={"file_path": "C:/workspace/tests/test.py", "line": 8})
    events = tuple(
        _event(metadata={"file_path": f"tests/test_{index}.py", "line": 8}) for index in range(3)
    )
    options = GitHubChecksNotifierOptions(
        repository="acme/storefront",
        head_sha="b" * 40,
        token="token",
        max_annotations=1,
    )

    result = build_github_check_payload(
        _payload(status=RunStatus.FAILED, events=(invalid_event, *events)),
        options,
    )

    assert len(result["output"]["annotations"]) == 1
    assert result["output"]["annotations"][0]["path"] == "tests/test_0.py"
    assert "2 additional source annotations omitted" in result["output"]["summary"]


def test_github_checks_plugin_registers_through_public_contract() -> None:
    registry = PluginRegistry()
    registry.register_plugin(GitHubChecksNotifierPlugin(), name="github_checks")

    assert [item.name for item in registry.list_notifiers()] == ["github_checks"]


def test_github_checks_reject_invalid_commit_sha() -> None:
    with pytest.raises(ValueError, match="40- or 64-character"):
        GitHubChecksNotifierOptions(repository="acme/storefront", head_sha="bad", token="token")


def test_github_checks_reject_repository_url_delimiters() -> None:
    with pytest.raises(ValueError):
        GitHubChecksNotifierOptions(repository="acme/storefront?redirect=evil", token="token")
