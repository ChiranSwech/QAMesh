"""Notification plugin contract established early for downstream Phase 7 integrations."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from qamesh.core.events.schema_v1 import EventSchemaV1, RunRecord


class NotifierMetadata(BaseModel):
    """Metadata identifying a notification integration plugin."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$")
    version: str = Field(min_length=1)
    description: str = Field(min_length=1)


class NotificationPayload(BaseModel):
    """Standardized post-run payload dispatched to registered NotifierPlugins."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run: RunRecord
    events: tuple[EventSchemaV1, ...]
    trigger: str = "run_completed"
    config: dict[str, Any] = Field(default_factory=dict[str, Any])


@runtime_checkable
class NotifierPlugin(Protocol):
    """Protocol implemented by Slack, Teams, Jira, and GitHub notifiers."""

    @property
    def metadata(self) -> NotifierMetadata:
        """Return immutable metadata describing this notifier."""
        ...

    def validate_config(self, config: dict[str, Any]) -> None:
        """Validate notifier configuration before execution starts."""
        ...

    def notify(self, payload: NotificationPayload) -> None:
        """Dispatch a run notification."""
        ...
