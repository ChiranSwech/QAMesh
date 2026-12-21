"""TestRail automated test result notifier."""

from __future__ import annotations

import base64
import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from qamesh.core.contracts.notifier import NotificationPayload, NotifierMetadata, NotifierPlugin
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.notifiers.common import NotifierTrigger, request_json, should_notify
from qamesh.notifiers.test_management import mapped_final_attempts, result_comment


def _testrail_elapsed(duration_ms: float | None) -> str:
    """Format duration with TestRail's integer seconds/minutes timespan syntax."""
    seconds = math.ceil(max(0.0, duration_ms or 0.0) / 1000.0)
    if seconds == 0:
        return "0s"
    minutes, remaining = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if remaining:
        parts.append(f"{remaining}s")
    return " ".join(parts)


class TestRailCredentials(BaseModel):
    """Credentials shared by TestRail result delivery and explicit run creation."""

    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=1)
    username: str = Field(min_length=1)
    api_key: str = Field(min_length=1)
    timeout_seconds: float = Field(default=15.0, gt=0.0)


class TestRailNotifierOptions(TestRailCredentials):
    """Configuration for publishing results into an existing TestRail run."""

    run_id: int = Field(ge=1)
    case_id_map: dict[str, int] = Field(default_factory=dict[str, int])
    strict_mapping: bool = True
    notify_on: NotifierTrigger = "always"
    status_ids: dict[str, int] = Field(
        default_factory=lambda: {
            "passed": 1,
            "failed": 5,
            "error": 5,
            "skipped": 2,
            "warn": 4,
        }
    )
    version: str | None = None
    max_results_per_request: int = Field(default=250, ge=1, le=250)


def _testrail_auth_headers(username: str, api_key: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{api_key}".encode()).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def create_testrail_run(
    credentials: TestRailCredentials,
    *,
    project_id: int,
    suite_id: int,
    name: str,
    description: str,
    case_ids: list[int],
) -> int:
    """Create a TestRail run containing only the supplied mapped case IDs."""
    if project_id < 1 or suite_id < 1:
        raise ValueError("TestRail project_id and suite_id must be positive integers")
    if not name.strip():
        raise ValueError("TestRail run name cannot be empty")
    unique_case_ids = sorted(set(case_ids))
    if not unique_case_ids or any(case_id < 1 for case_id in unique_case_ids):
        raise ValueError("TestRail run creation requires positive mapped case IDs")

    _, response = request_json(
        "POST",
        f"{credentials.base_url.rstrip('/')}/index.php?/api/v2/add_run/{project_id}",
        headers=_testrail_auth_headers(credentials.username, credentials.api_key),
        payload={
            "suite_id": suite_id,
            "name": name.strip(),
            "description": description,
            "include_all": False,
            "case_ids": unique_case_ids,
        },
        timeout_seconds=credentials.timeout_seconds,
    )
    if not isinstance(response, dict):
        raise ValueError("TestRail add_run returned an invalid response")
    run_id = response.get("id")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id < 1:
        raise ValueError("TestRail add_run response did not contain a valid run ID")
    return run_id


def build_testrail_results(
    payload: NotificationPayload,
    opts: TestRailNotifierOptions,
) -> list[dict[str, Any]]:
    """Build one final result per mapped TestRail case, keeping retry count in comments."""
    selected = mapped_final_attempts(
        payload.events,
        direct_metadata_key="testrail_case_id",
        id_map=opts.case_id_map,
        strict_mapping=opts.strict_mapping,
    )
    results: list[dict[str, Any]] = []
    for case_id_text, event, retry_count in selected:
        try:
            case_id = int(case_id_text)
        except ValueError as exc:
            raise ValueError(
                f"TestRail case ID must be an integer, received '{case_id_text}'"
            ) from exc
        status_id = opts.status_ids.get(event.status.value)
        if status_id is None:
            raise ValueError(f"TestRail status_ids has no entry for QAMesh status '{event.status}'")
        result: dict[str, Any] = {
            "case_id": case_id,
            "status_id": status_id,
            "comment": result_comment(event, retry_count),
            "elapsed": _testrail_elapsed(event.duration_ms),
            "environment": event.environment,
        }
        if opts.version:
            result["version"] = opts.version
        results.append(result)
    return results


class TestRailNotifier:
    """Publish mapped QAMesh results to an existing TestRail run in bulk requests."""

    @property
    def metadata(self) -> NotifierMetadata:
        return NotifierMetadata(
            name="testrail",
            version="0.1.0",
            description="Publishes mapped QAMesh test results to an existing TestRail run.",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        TestRailNotifierOptions.model_validate(config)

    def notify(self, payload: NotificationPayload) -> None:
        opts = TestRailNotifierOptions.model_validate(payload.config)
        if not should_notify(payload.run, opts.notify_on):
            return
        headers = _testrail_auth_headers(opts.username, opts.api_key)
        endpoint = (
            f"{opts.base_url.rstrip('/')}/index.php?/api/v2/add_results_for_cases/{opts.run_id}"
        )
        results = build_testrail_results(payload, opts)
        for offset in range(0, len(results), opts.max_results_per_request):
            batch = results[offset : offset + opts.max_results_per_request]
            request_json(
                "POST",
                endpoint,
                headers=headers,
                payload={"results": batch},
                timeout_seconds=opts.timeout_seconds,
            )


class TestRailNotifierPlugin:
    """Pluggy plugin exposing TestRailNotifier."""

    @hookimpl
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        return [TestRailNotifier()]
