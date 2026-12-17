"""Fingerprint-deduplicated Jira issue NotifierPlugin implementation."""

from __future__ import annotations

import base64
import urllib.parse
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from qamesh.core.contracts.notifier import NotificationPayload, NotifierMetadata, NotifierPlugin
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.notifiers.common import (
    NotifierTrigger,
    extract_failure_clusters,
    request_json,
    should_notify,
)


class JiraNotifierOptions(BaseModel):
    """Validated configuration options for fingerprint-deduplicated Jira reporting."""

    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=1)
    project_key: str = Field(min_length=1)
    issue_type: str = "Bug"
    email: str | None = None
    api_token: str | None = None
    bearer_token: str | None = None
    labels: list[str] = Field(default_factory=lambda: ["qamesh"])
    notify_on: NotifierTrigger = "on_failure"
    deduplicate_by_fingerprint: bool = True
    add_comment_on_duplicate: bool = True
    dedup_label_prefix: str = "qamesh-fp-"
    max_issues_per_run: int = Field(default=5, ge=1, le=20)
    timeout_seconds: float = Field(default=10.0, gt=0.0)

    @model_validator(mode="after")
    def _validate_auth(self) -> JiraNotifierOptions:
        has_basic = bool(self.email and self.api_token)
        has_bearer = bool(self.bearer_token)
        if not has_basic and not has_bearer:
            raise ValueError(
                "JiraNotifier requires either ('email' and 'api_token') or 'bearer_token'"
            )
        return self

    def auth_headers(self) -> dict[str, str]:
        if self.bearer_token:
            return {"Authorization": f"Bearer {self.bearer_token}"}
        assert self.email and self.api_token
        raw = f"{self.email}:{self.api_token}".encode()
        return {"Authorization": f"Basic {base64.b64encode(raw).decode('ascii')}"}


def _adf_paragraph(text: str) -> dict[str, Any]:
    return {
        "type": "doc",
        "version": 1,
        "content": [
            {
                "type": "paragraph",
                "content": [{"type": "text", "text": text}],
            }
        ],
    }


def build_jira_issue_payload(
    *,
    opts: JiraNotifierOptions,
    payload: NotificationPayload,
    cluster: dict[str, Any],
) -> dict[str, Any]:
    """Construct a Jira Cloud REST v3 create-issue payload tagged by error_fingerprint."""
    fp = str(cluster["fingerprint"])
    fp_label = f"{opts.dedup_label_prefix}{fp}"
    labels = sorted({*opts.labels, fp_label})
    summary = f"[QAMesh:{fp}] {cluster['error_type']}: {str(cluster['message'])[:140]}"
    evidence_text = ", ".join(cluster["evidence_paths"][:5]) or "none"
    cases_text = ", ".join(cluster["test_cases"][:5])
    body_text = (
        f"Project: {payload.run.project_name} ({payload.run.environment})\n"
        f"Run ID: {payload.run.run_id} | Trace ID: {payload.run.trace_id}\n"
        f"Fingerprint: {fp} (occurrences in run: {cluster['count']})\n"
        f"Affected Tests: {cases_text}\n"
        f"Evidence Paths: {evidence_text}"
    )
    return {
        "fields": {
            "project": {"key": opts.project_key},
            "summary": summary[:254],
            "issuetype": {"name": opts.issue_type},
            "labels": labels,
            "description": _adf_paragraph(body_text),
        }
    }


class JiraNotifier:
    """NotifierPlugin opening fingerprint-deduplicated Jira bugs or recurrence comments."""

    def __init__(self) -> None:
        self._last_opts: JiraNotifierOptions | None = None

    @property
    def metadata(self) -> NotifierMetadata:
        return NotifierMetadata(
            name="jira",
            version="0.1.0",
            description="Jira REST notifier deduplicating tickets via error_fingerprint labels.",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        self._last_opts = JiraNotifierOptions.model_validate(config)

    def notify(self, payload: NotificationPayload) -> None:
        opts = (
            JiraNotifierOptions.model_validate(payload.config)
            if payload.config
            else self._last_opts
        )
        if opts is None:
            raise ValueError("JiraNotifier requires configuration before notify()")
        if not should_notify(payload.run, opts.notify_on):
            return

        clusters = extract_failure_clusters(payload.events)[: opts.max_issues_per_run]
        if not clusters:
            return

        headers = opts.auth_headers()
        base = opts.base_url.rstrip("/")

        for cluster in clusters:
            fp = str(cluster["fingerprint"])
            fp_label = f"{opts.dedup_label_prefix}{fp}"
            existing_key: str | None = None

            if opts.deduplicate_by_fingerprint:
                jql = (
                    f'project = "{opts.project_key}" AND labels = "{fp_label}" '
                    "AND statusCategory != Done"
                )
                search_url = f"{base}/rest/api/3/search?jql={urllib.parse.quote(jql)}"
                _, search_res = request_json(
                    "GET",
                    search_url,
                    headers=headers,
                    timeout_seconds=opts.timeout_seconds,
                )
                if isinstance(search_res, dict) and isinstance(search_res.get("issues"), list):
                    issues = search_res["issues"]
                    if issues and isinstance(issues[0], dict) and issues[0].get("key"):
                        existing_key = str(issues[0]["key"])

            if existing_key is not None:
                if opts.add_comment_on_duplicate:
                    comment_url = f"{base}/rest/api/3/issue/{existing_key}/comment"
                    msg = (
                        f"QAMesh fingerprint `{fp}` recurred in run `{payload.run.run_id}` "
                        f"(trace_id `{payload.run.trace_id}`, occurrences={cluster['count']})."
                    )
                    request_json(
                        "POST",
                        comment_url,
                        headers=headers,
                        payload={"body": _adf_paragraph(msg)},
                        timeout_seconds=opts.timeout_seconds,
                    )
            else:
                create_url = f"{base}/rest/api/3/issue"
                issue_payload = build_jira_issue_payload(
                    opts=opts,
                    payload=payload,
                    cluster=cluster,
                )
                request_json(
                    "POST",
                    create_url,
                    headers=headers,
                    payload=issue_payload,
                    timeout_seconds=opts.timeout_seconds,
                )


class JiraNotifierPlugin:
    """Built-in pluggy plugin exposing JiraNotifier."""

    @hookimpl
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        return [JiraNotifier()]
