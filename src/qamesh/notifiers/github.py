"""GitHub sticky Pull Request comment NotifierPlugin implementation."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from qamesh.core.contracts.notifier import NotificationPayload, NotifierMetadata, NotifierPlugin
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.notifiers.common import (
    NotifierTrigger,
    request_json,
    should_notify,
    summarize_run_facts,
)


class GitHubNotifierOptions(BaseModel):
    """Validated configuration options for sticky GitHub Pull Request summary comments."""

    model_config = ConfigDict(extra="forbid")

    api_base_url: str = "https://api.github.com"
    repository: str = Field(pattern=r"^[^/]+/[^/]+$")
    pr_number: int = Field(ge=1)
    token: str = Field(min_length=1)
    sticky_marker: str = "<!-- qamesh-sticky-pr-report -->"
    notify_on: NotifierTrigger = "always"
    dashboard_url: str | None = None
    max_failures: int = Field(default=5, ge=1, le=20)
    timeout_seconds: float = Field(default=10.0, gt=0.0)


def build_github_pr_comment_body(
    payload: NotificationPayload,
    opts: GitHubNotifierOptions,
) -> str:
    """Render deterministic Markdown PR summary prefixed by a sticky marker comment."""
    facts = summarize_run_facts(payload)
    lines = [
        opts.sticky_marker,
        f"### QAMesh Quality Report — `{facts['status']}`",
        "",
        f"- **Project / Env:** `{facts['project_name']}` / `{facts['environment']}`",
        f"- **Run ID:** `{facts['run_id']}` | **Trace ID:** `{facts['trace_id']}`",
        f"- **Engines:** `{facts['engines']}`",
        (
            f"- **Results:** **{facts['passed']} passed**, **{facts['failed']} failed**, "
            f"**{facts['errors']} errors** ({facts['pass_rate']}% in {facts['duration_sec']}s)"
        ),
    ]

    if opts.dashboard_url:
        lines.append(f"- **Dashboard:** {opts.dashboard_url.rstrip('/')}/#/runs/{facts['run_id']}")

    clusters = list(facts["clusters"])[: opts.max_failures]
    if clusters:
        lines.extend(["", "#### Failure Clusters", ""])
        lines.append("| Fingerprint | Count | Type | Message |")
        lines.append("| :--- | ---: | :--- | :--- |")
        for c in clusters:
            msg = str(c["message"]).replace("|", "\\|").splitlines()[0][:120]
            lines.append(f"| `{c['fingerprint']}` | {c['count']} | `{c['error_type']}` | {msg} |")

    lines.append("")
    return "\n".join(lines)


class GitHubPRNotifier:
    """NotifierPlugin creating or updating a sticky comment on a GitHub Pull Request."""

    def __init__(self) -> None:
        self._last_opts: GitHubNotifierOptions | None = None

    @property
    def metadata(self) -> NotifierMetadata:
        return NotifierMetadata(
            name="github",
            version="0.1.0",
            description="GitHub Pull Request notifier updating a sticky Markdown quality report.",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        self._last_opts = GitHubNotifierOptions.model_validate(config)

    def notify(self, payload: NotificationPayload) -> None:
        opts = (
            GitHubNotifierOptions.model_validate(payload.config)
            if payload.config
            else self._last_opts
        )
        if opts is None:
            raise ValueError("GitHubPRNotifier requires configuration before notify()")
        if not should_notify(payload.run, opts.notify_on):
            return

        headers = {
            "Authorization": f"Bearer {opts.token}",
            "Accept": "application/vnd.github+json",
        }
        api_base = opts.api_base_url.rstrip("/")
        comments_url = f"{api_base}/repos/{opts.repository}/issues/{opts.pr_number}/comments"
        _, existing = request_json(
            "GET",
            comments_url,
            headers=headers,
            timeout_seconds=opts.timeout_seconds,
        )

        existing_comment_id: int | None = None
        if isinstance(existing, list):
            for item in existing:
                if (
                    isinstance(item, dict)
                    and isinstance(item.get("body"), str)
                    and opts.sticky_marker in item["body"]
                    and isinstance(item.get("id"), int)
                ):
                    existing_comment_id = item["id"]
                    break

        body_text = build_github_pr_comment_body(payload, opts)
        if existing_comment_id is not None:
            patch_url = f"{api_base}/repos/{opts.repository}/issues/comments/{existing_comment_id}"
            request_json(
                "PATCH",
                patch_url,
                headers=headers,
                payload={"body": body_text},
                timeout_seconds=opts.timeout_seconds,
            )
        else:
            request_json(
                "POST",
                comments_url,
                headers=headers,
                payload={"body": body_text},
                timeout_seconds=opts.timeout_seconds,
            )


class GitHubPRNotifierPlugin:
    """Built-in pluggy plugin exposing GitHubPRNotifier."""

    @hookimpl
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        return [GitHubPRNotifier()]
