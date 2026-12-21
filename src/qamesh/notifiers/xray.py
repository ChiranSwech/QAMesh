"""Xray Cloud test execution result notifier."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from qamesh.core.contracts.notifier import NotificationPayload, NotifierMetadata, NotifierPlugin
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.notifiers.common import NotifierTrigger, request_json, should_notify
from qamesh.notifiers.test_management import mapped_final_attempts, result_comment


class XrayNotifierOptions(BaseModel):
    """Configuration for publishing results to Xray Cloud."""

    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(min_length=1)
    client_secret: str = Field(min_length=1)
    project_key: str = Field(min_length=1)
    api_base_url: str = "https://xray.cloud.getxray.app"
    test_execution_key: str | None = None
    test_plan_key: str | None = None
    test_environments: list[str] = Field(default_factory=list[str])
    test_key_map: dict[str, str] = Field(default_factory=dict[str, str])
    strict_mapping: bool = True
    notify_on: NotifierTrigger = "always"
    status_map: dict[str, str] = Field(
        default_factory=lambda: {
            "passed": "PASSED",
            "failed": "FAILED",
            "error": "FAILED",
            "skipped": "TODO",
            "warn": "TODO",
        }
    )
    timeout_seconds: float = Field(default=15.0, gt=0.0)


def build_xray_execution_payload(
    payload: NotificationPayload,
    opts: XrayNotifierOptions,
) -> dict[str, Any]:
    """Build an Xray JSON import payload, retaining one final status per mapped test."""
    selected = mapped_final_attempts(
        payload.events,
        direct_metadata_key="xray_test_key",
        id_map=opts.test_key_map,
        strict_mapping=opts.strict_mapping,
    )
    tests: list[dict[str, Any]] = []
    for test_key, event, retry_count in selected:
        status = opts.status_map.get(event.status.value)
        if not status:
            raise ValueError(f"Xray status_map has no entry for QAMesh status '{event.status}'")
        tests.append(
            {
                "testKey": test_key,
                "status": status,
                "start": event.started_at.isoformat(),
                "finish": event.ended_at.isoformat(),
                "comment": result_comment(event, retry_count),
            }
        )

    result: dict[str, Any] = {"tests": tests}
    if opts.test_execution_key:
        result["testExecutionKey"] = opts.test_execution_key
    else:
        started_at = min(event.started_at for _, event, _ in selected)
        finished_at = max(event.ended_at for _, event, _ in selected)
        info: dict[str, Any] = {
            "project": opts.project_key,
            "summary": f"QAMesh {payload.run.project_name} run {payload.run.run_id}",
            "description": (
                f"QAMesh run {payload.run.run_id}; environment {payload.run.environment}; "
                f"trace {payload.run.trace_id}"
            ),
            "startDate": started_at.isoformat(),
            "finishDate": finished_at.isoformat(),
        }
        if opts.test_plan_key:
            info["testPlanKey"] = opts.test_plan_key
        if opts.test_environments:
            info["testEnvironments"] = opts.test_environments
        result["info"] = info
    return result


class XrayNotifier:
    """Publish mapped final test results to Xray Cloud's execution import API."""

    @property
    def metadata(self) -> NotifierMetadata:
        return NotifierMetadata(
            name="xray",
            version="0.1.0",
            description="Publishes mapped QAMesh test results to Xray Cloud.",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        XrayNotifierOptions.model_validate(config)

    def notify(self, payload: NotificationPayload) -> None:
        opts = XrayNotifierOptions.model_validate(payload.config)
        if not should_notify(payload.run, opts.notify_on):
            return
        base = opts.api_base_url.rstrip("/")
        _, raw_token = request_json(
            "POST",
            f"{base}/api/v2/authenticate",
            payload={"client_id": opts.client_id, "client_secret": opts.client_secret},
            timeout_seconds=opts.timeout_seconds,
        )
        if not isinstance(raw_token, str) or not raw_token.strip():
            raise ValueError("Xray authentication returned an empty or invalid token")
        request_json(
            "POST",
            f"{base}/api/v2/import/execution",
            headers={"Authorization": f"Bearer {raw_token.strip()}"},
            payload=build_xray_execution_payload(payload, opts),
            timeout_seconds=opts.timeout_seconds,
        )


class XrayNotifierPlugin:
    """Pluggy plugin exposing XrayNotifier."""

    @hookimpl
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        return [XrayNotifier()]
