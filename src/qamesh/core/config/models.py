"""Pydantic v2 configuration schemas for QAMesh."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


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
    fail_fast: bool = False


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


class QAMeshConfig(BaseModel):
    """Root validated configuration model for a QAMesh workspace."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["1"] = "1"
    project_name: str = Field(default="qamesh-project", min_length=1)
    environment: str = Field(default="local", min_length=1)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    engines: dict[str, EngineInstanceConfig] = Field(default_factory=dict)
    notifiers: dict[str, NotifierInstanceConfig] = Field(default_factory=dict)
