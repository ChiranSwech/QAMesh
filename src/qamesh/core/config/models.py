"""Pydantic v2 configuration schemas for QAMesh."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StorageConfig(BaseModel):
    """Persistence configuration for execution runs and events."""

    model_config = ConfigDict(extra="forbid")

    backend: Literal["sqlite"] = "sqlite"
    sqlite_path: Path = Path(".qamesh/qamesh.db")


class ExecutionConfig(BaseModel):
    """Runtime execution defaults and safety limits."""

    model_config = ConfigDict(extra="forbid")

    artifacts_dir: Path = Path(".qamesh/artifacts")
    default_timeout_seconds: float = Field(default=300.0, gt=0.0)
    cancel_grace_seconds: float = Field(default=5.0, gt=0.0)
    fail_fast: bool = False
    worker_isolation: Literal["thread", "process"] = "thread"
    isolated_engines: list[str] = Field(default_factory=list)


class LoggingConfig(BaseModel):
    """Structured logging preferences."""

    model_config = ConfigDict(extra="forbid")

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_format: bool = False


class EngineInstanceConfig(BaseModel):
    """Configuration block for an individual engine adapter."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


class NotifierInstanceConfig(BaseModel):
    """Configuration block for an individual notifier plugin."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    options: dict[str, Any] = Field(default_factory=dict)


class ProviderInstanceConfig(BaseModel):
    """Opt-in configuration block for an optional LLM or Vision provider plugin."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    model: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class PermissionProfile(StrEnum):
    """Governance profiles controlling what actions MCP/automation callers may invoke."""

    READ_ONLY = "read_only"
    EXECUTE = "execute"
    AUTHOR = "author"


class MCPConfig(BaseModel):
    """Configuration defaults for the QAMesh MCP Server (Phase 2)."""

    model_config = ConfigDict(extra="forbid")

    permission_profile: PermissionProfile = PermissionProfile.EXECUTE
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    max_evidence_bytes: int = Field(default=65536, ge=1024, le=1048576)
    allow_command_overrides: bool = False
    allow_insecure_remote: bool = False
    approval_token: str | None = None
    allowed_origins: list[str] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=list)


class ReportBrandingConfig(BaseModel):
    """Safe portable report identity and visual theme settings."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="QAMesh Quality Report", min_length=1, max_length=120)
    subtitle: str = Field(default="Standalone Hybrid Execution & Evidence Report", max_length=200)
    logo_text: str = Field(default="QM", min_length=1, max_length=4)
    logo_path: Path | None = None
    accent_color: str = Field(default="#6366f1", pattern=r"^#[0-9A-Fa-f]{6}$")


class ReportColumnConfig(BaseModel):
    """One CSV export column sourced from an allowlisted event field or metadata key."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80)
    source: str = Field(
        pattern=(
            r"^(status|test_case|test_id|owner|priority|module|feature|engine_name|layer|"
            r"suite_name|environment|duration_ms|error_fingerprint|metadata\.[A-Za-z0-9_.-]+)$"
        )
    )


class QAMeshConfig(BaseModel):
    """Root validated configuration model for a QAMesh workspace."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["1"] = "1"
    project_name: str = Field(default="qamesh-project", min_length=1)
    environment: str = Field(default="local", min_length=1)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    mcp: MCPConfig = Field(default_factory=MCPConfig)
    release_policy: dict[str, Any] = Field(default_factory=dict[str, Any])
    requirements_inventory: Path | None = None
    report_branding: ReportBrandingConfig = Field(default_factory=ReportBrandingConfig)
    report_columns: list[ReportColumnConfig] = Field(
        default_factory=lambda: [
            ReportColumnConfig(label="Status", source="status"),
            ReportColumnConfig(label="Test", source="test_case"),
            ReportColumnConfig(label="Owner", source="owner"),
            ReportColumnConfig(label="Priority", source="priority"),
            ReportColumnConfig(label="Module", source="module"),
            ReportColumnConfig(label="Feature", source="feature"),
            ReportColumnConfig(label="Engine", source="engine_name"),
            ReportColumnConfig(label="Duration (ms)", source="duration_ms"),
        ]
    )
    engines: dict[str, EngineInstanceConfig] = Field(default_factory=dict)
    notifiers: dict[str, NotifierInstanceConfig] = Field(default_factory=dict)
    providers: dict[str, ProviderInstanceConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_report_columns(self) -> QAMeshConfig:
        sources = [column.source for column in self.report_columns]
        if len(sources) != len(set(sources)):
            raise ValueError("Report column sources must be unique")
        if len(self.report_columns) > 32:
            raise ValueError("At most 32 report columns can be configured")
        return self
