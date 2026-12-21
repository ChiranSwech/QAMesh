"""GitHub Checks API notifier for QAMesh run quality gates."""

from __future__ import annotations

import os
import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from qamesh.core.config import redact_text
from qamesh.core.contracts.notifier import NotificationPayload, NotifierMetadata, NotifierPlugin
from qamesh.core.events.schema_v1 import EventSchemaV1, EventStatus, RunStatus
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.notifiers.common import (
    NotifierTrigger,
    request_json,
    should_notify,
    summarize_run_facts,
)


def _valid_head_sha(value: str) -> bool:
    return len(value) in {40, 64} and re.fullmatch(r"[0-9a-fA-F]+", value) is not None


class GitHubChecksNotifierOptions(BaseModel):
    """Configuration for publishing a completed QAMesh run as a GitHub Check Run."""

    model_config = ConfigDict(extra="forbid")

    api_base_url: str = "https://api.github.com"
    repository: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$",
    )
    head_sha: str | None = None
    token: str | None = Field(default=None, min_length=1)
    repository_env: str = Field(default="GITHUB_REPOSITORY", min_length=1)
    head_sha_env: str = Field(default="GITHUB_SHA", min_length=1)
    token_env: str = Field(default="GITHUB_TOKEN", min_length=1)
    check_name: str = Field(default="QAMesh Quality Gate", min_length=1, max_length=100)
    details_url: str | None = None
    notify_on: NotifierTrigger = "always"
    max_annotations: int = Field(default=50, ge=0, le=50)
    timeout_seconds: float = Field(default=15.0, gt=0.0)

    @field_validator("head_sha")
    @classmethod
    def _validate_head_sha(cls, value: str | None) -> str | None:
        if value is not None and not _valid_head_sha(value):
            raise ValueError("head_sha must be a 40- or 64-character hexadecimal commit ID")
        return value


def _resolve_value(value: str | None, env_name: str) -> str | None:
    resolved = value or os.environ.get(env_name)
    return resolved.strip() if resolved and resolved.strip() else None


def _annotation_for_event(event: EventSchemaV1) -> dict[str, Any] | None:
    """Convert a failed/warning event with safe source coordinates into an annotation."""
    if event.status not in {EventStatus.FAILED, EventStatus.ERROR, EventStatus.WARN}:
        return None
    raw_path = event.metadata.get("file_path", event.metadata.get("file"))
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    normalized_path = raw_path.strip().replace("\\", "/")
    posix_path = PurePosixPath(normalized_path)
    windows_path = PureWindowsPath(raw_path.strip())
    if (
        posix_path.is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
        or not posix_path.parts
        or any(part in {"", ".", ".."} for part in posix_path.parts)
    ):
        return None

    raw_start = event.metadata.get("start_line", event.metadata.get("line"))
    raw_end = event.metadata.get("end_line", raw_start)
    if isinstance(raw_start, bool) or not isinstance(raw_start, int) or raw_start < 1:
        return None
    if isinstance(raw_end, bool) or not isinstance(raw_end, int) or raw_end < raw_start:
        return None

    if event.error is not None:
        message = f"{event.error.error_type}: {event.error.message}"
    else:
        message = f"QAMesh test status: {event.status.value}"
    annotation_level = "warning" if event.status == EventStatus.WARN else "failure"
    return {
        "path": posix_path.as_posix(),
        "start_line": raw_start,
        "end_line": raw_end,
        "annotation_level": annotation_level,
        "title": f"{event.suite_name}::{event.test_case}"[:255],
        "message": redact_text(message)[:60000],
    }


def _conclusion_for_status(status: RunStatus) -> str:
    if status == RunStatus.PASSED:
        return "success"
    if status == RunStatus.INTERRUPTED:
        return "cancelled"
    if status == RunStatus.RUNNING:
        return "neutral"
    return "failure"


def build_github_check_payload(
    payload: NotificationPayload,
    opts: GitHubChecksNotifierOptions,
) -> dict[str, Any]:
    """Build a completed Check Run with a concise report and bounded source annotations."""
    facts = summarize_run_facts(payload)
    title = f"QAMesh: {facts['status']}"
    summary_lines = [
        f"**Project / environment:** {facts['project_name']} / {facts['environment']}",
        f"**Run:** `{facts['run_id']}` · **Trace:** `{facts['trace_id']}`",
        f"**Engines:** {facts['engines']}",
        (
            f"**Results:** {facts['passed']} passed, {facts['failed']} failed, "
            f"{facts['errors']} errors, {facts['skipped']} skipped · "
            f"{facts['pass_rate']}% pass rate · {facts['duration_sec']}s"
        ),
    ]
    clusters = list(facts["clusters"])
    if clusters:
        summary_lines.extend(["", "**Failure clusters**"])
        for cluster in clusters[:25]:
            message = str(cluster["message"]).replace("\n", " ").strip()[:300]
            summary_lines.append(f"- {cluster['count']} x {cluster['error_type']}: {message}")
    all_annotations = [
        annotation
        for event in payload.events
        if (annotation := _annotation_for_event(event)) is not None
    ]
    annotations = all_annotations[: opts.max_annotations]
    omitted = max(0, len(all_annotations) - len(annotations))
    if omitted:
        summary_lines.extend(
            ["", f"{omitted} additional source annotations omitted by max_annotations."]
        )
    result: dict[str, Any] = {
        "name": opts.check_name,
        "external_id": payload.run.run_id,
        "status": "completed",
        "conclusion": _conclusion_for_status(payload.run.status),
        "started_at": payload.run.started_at.isoformat(),
        "completed_at": (payload.run.ended_at or payload.run.started_at).isoformat(),
        "output": {
            "title": title,
            "summary": "\n".join(summary_lines)[:65535],
        },
    }
    if opts.details_url:
        result["details_url"] = opts.details_url
    if opts.max_annotations:
        selected = annotations[: opts.max_annotations]
        if selected:
            result["output"]["annotations"] = selected
    return result


class GitHubChecksNotifier:
    """Create one completed Check Run for a QAMesh run on a GitHub commit."""

    @property
    def metadata(self) -> NotifierMetadata:
        return NotifierMetadata(
            name="github_checks",
            version="0.1.0",
            description="Publishes QAMesh run outcomes and source annotations as GitHub Checks.",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        GitHubChecksNotifierOptions.model_validate(config)

    def notify(self, payload: NotificationPayload) -> None:
        opts = GitHubChecksNotifierOptions.model_validate(payload.config)
        if not should_notify(payload.run, opts.notify_on):
            return

        repository = _resolve_value(opts.repository, opts.repository_env)
        head_sha = _resolve_value(opts.head_sha, opts.head_sha_env)
        token = _resolve_value(opts.token, opts.token_env)
        if repository is None:
            raise ValueError(f"GitHub repository not configured (set {opts.repository_env})")
        if head_sha is None or not _valid_head_sha(head_sha):
            raise ValueError(f"GitHub commit SHA not configured (set {opts.head_sha_env})")
        if token is None:
            raise ValueError(f"GitHub token not configured (set {opts.token_env})")

        run_payload = build_github_check_payload(payload, opts)
        run_payload["head_sha"] = head_sha
        api_base = opts.api_base_url.rstrip("/")
        endpoint = f"{api_base}/repos/{repository}/check-runs"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        _, response = request_json(
            "POST",
            endpoint,
            headers=headers,
            payload=run_payload,
            timeout_seconds=opts.timeout_seconds,
        )
        if (
            not isinstance(response, dict)
            or isinstance(response.get("id"), bool)
            or not isinstance(response.get("id"), int)
            or response["id"] < 1
        ):
            raise ValueError("GitHub create check run returned an invalid response")


class GitHubChecksNotifierPlugin:
    """Pluggy plugin exposing GitHubChecksNotifier."""

    @hookimpl
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        return [GitHubChecksNotifier()]
