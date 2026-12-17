"""Slack Block Kit NotifierPlugin implementation."""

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


class SlackNotifierOptions(BaseModel):
    """Validated configuration options for Slack Block Kit webhook notifications."""

    model_config = ConfigDict(extra="forbid")

    webhook_url: str = Field(min_length=1)
    notify_on: NotifierTrigger = "always"
    channel: str | None = None
    username: str = "QAMesh"
    dashboard_url: str | None = None
    max_failures: int = Field(default=5, ge=1, le=20)
    timeout_seconds: float = Field(default=10.0, gt=0.0)


def build_slack_block_kit_payload(
    payload: NotificationPayload,
    opts: SlackNotifierOptions,
) -> dict[str, Any]:
    """Render a Slack Block Kit message body from NotificationPayload."""
    facts = summarize_run_facts(payload)
    emoji = ":white_check_mark:" if facts["raw_status"] == "passed" else ":x:"
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": (
                    f"QAMesh {facts['status']}: {facts['project_name']} ({facts['environment']})"
                ),
                "emoji": True,
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Status:*\n{emoji} {facts['status']}"},
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*Pass Rate:*\n{facts['pass_rate']}% ({facts['passed']}/{facts['total']})"
                    ),
                },
                {"type": "mrkdwn", "text": f"*Engines:*\n{facts['engines']}"},
                {"type": "mrkdwn", "text": f"*Duration:*\n{facts['duration_sec']}s"},
                {"type": "mrkdwn", "text": f"*Run ID:*\n`{facts['run_id']}`"},
                {"type": "mrkdwn", "text": f"*Trace ID:*\n`{facts['trace_id']}`"},
            ],
        },
    ]

    clusters = list(facts["clusters"])[: opts.max_failures]
    if clusters:
        lines = [
            f"• `{c['fingerprint']}` ({c['count']}x) *{c['error_type']}*: {c['message']}"
            for c in clusters
        ]
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Failure Clusters:*\n" + "\n".join(lines),
                },
            }
        )

    if opts.dashboard_url:
        run_link = f"{opts.dashboard_url.rstrip('/')}/#/runs/{facts['run_id']}"
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Open Run in QAMesh"},
                        "url": run_link,
                    }
                ],
            }
        )

    body: dict[str, Any] = {
        "username": opts.username,
        "text": (
            f"QAMesh {facts['status']} — {facts['project_name']} "
            f"({facts['passed']}/{facts['total']} passed)"
        ),
        "blocks": blocks,
    }
    if opts.channel:
        body["channel"] = opts.channel
    return body


class SlackNotifier:
    """NotifierPlugin dispatching rich Slack Block Kit summaries to Incoming Webhooks."""

    def __init__(self) -> None:
        self._last_opts: SlackNotifierOptions | None = None

    @property
    def metadata(self) -> NotifierMetadata:
        return NotifierMetadata(
            name="slack",
            version="0.1.0",
            description="Slack Incoming Webhook notifier with Block Kit run & cluster summaries.",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        self._last_opts = SlackNotifierOptions.model_validate(config)

    def notify(self, payload: NotificationPayload) -> None:
        opts = (
            SlackNotifierOptions.model_validate(payload.config)
            if payload.config
            else self._last_opts
        )
        if opts is None:
            raise ValueError("SlackNotifier requires configuration before notify()")
        if not should_notify(payload.run, opts.notify_on):
            return
        body = build_slack_block_kit_payload(payload, opts)
        request_json("POST", opts.webhook_url, payload=body, timeout_seconds=opts.timeout_seconds)


class SlackNotifierPlugin:
    """Built-in pluggy plugin exposing SlackNotifier."""

    @hookimpl
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        return [SlackNotifier()]
