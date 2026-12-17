"""Microsoft Teams Adaptive Card NotifierPlugin implementation."""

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


class TeamsNotifierOptions(BaseModel):
    """Validated configuration options for Microsoft Teams Adaptive Card webhooks."""

    model_config = ConfigDict(extra="forbid")

    webhook_url: str = Field(min_length=1)
    notify_on: NotifierTrigger = "always"
    dashboard_url: str | None = None
    max_failures: int = Field(default=5, ge=1, le=20)
    timeout_seconds: float = Field(default=10.0, gt=0.0)


def build_teams_adaptive_card(
    payload: NotificationPayload,
    opts: TeamsNotifierOptions,
) -> dict[str, Any]:
    """Render a Microsoft Teams Adaptive Card v1.4 webhook envelope."""
    facts = summarize_run_facts(payload)
    color = "Good" if facts["raw_status"] == "passed" else "Attention"

    card_body: list[dict[str, Any]] = [
        {
            "type": "TextBlock",
            "size": "Large",
            "weight": "Bolder",
            "color": color,
            "text": f"QAMesh {facts['status']}: {facts['project_name']} ({facts['environment']})",
        },
        {
            "type": "FactSet",
            "facts": [
                {"title": "Run ID", "value": facts["run_id"]},
                {"title": "Trace ID", "value": facts["trace_id"]},
                {"title": "Engines", "value": facts["engines"]},
                {
                    "title": "Counts",
                    "value": (
                        f"{facts['passed']} passed / {facts['failed']} failed / "
                        f"{facts['errors']} errors ({facts['pass_rate']}%)"
                    ),
                },
                {"title": "Duration", "value": f"{facts['duration_sec']}s"},
            ],
        },
    ]

    clusters = list(facts["clusters"])[: opts.max_failures]
    if clusters:
        cluster_items = [
            {
                "type": "TextBlock",
                "wrap": True,
                "text": (
                    f"- **[{c['fingerprint']}]** ({c['count']}x) {c['error_type']}: {c['message']}"
                ),
            }
            for c in clusters
        ]
        card_body.append(
            {
                "type": "Container",
                "style": "emphasis",
                "items": [
                    {"type": "TextBlock", "weight": "Bolder", "text": "Failure Clusters"},
                    *cluster_items,
                ],
            }
        )

    actions: list[dict[str, Any]] = []
    if opts.dashboard_url:
        actions.append(
            {
                "type": "Action.OpenUrl",
                "title": "Inspect Run in QAMesh",
                "url": f"{opts.dashboard_url.rstrip('/')}/#/runs/{facts['run_id']}",
            }
        )

    card_content: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.4",
        "body": card_body,
    }
    if actions:
        card_content["actions"] = actions

    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": card_content,
            }
        ],
    }


class TeamsNotifier:
    """NotifierPlugin dispatching Adaptive Cards to Microsoft Teams webhooks."""

    def __init__(self) -> None:
        self._last_opts: TeamsNotifierOptions | None = None

    @property
    def metadata(self) -> NotifierMetadata:
        return NotifierMetadata(
            name="teams",
            version="0.1.0",
            description="Microsoft Teams Incoming Webhook notifier emitting Adaptive Cards v1.4.",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        self._last_opts = TeamsNotifierOptions.model_validate(config)

    def notify(self, payload: NotificationPayload) -> None:
        opts = (
            TeamsNotifierOptions.model_validate(payload.config)
            if payload.config
            else self._last_opts
        )
        if opts is None:
            raise ValueError("TeamsNotifier requires configuration before notify()")
        if not should_notify(payload.run, opts.notify_on):
            return
        body = build_teams_adaptive_card(payload, opts)
        request_json("POST", opts.webhook_url, payload=body, timeout_seconds=opts.timeout_seconds)


class TeamsNotifierPlugin:
    """Built-in pluggy plugin exposing TeamsNotifier."""

    @hookimpl
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        return [TeamsNotifier()]
