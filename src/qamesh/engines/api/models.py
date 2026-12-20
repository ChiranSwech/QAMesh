"""Pydantic configuration models for the QAMesh API engine adapter."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ApiRequestSpec(BaseModel):
    """Declarative HTTP check executed by the native HTTPX API engine."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str = Field(min_length=1)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"] = "GET"
    url: str = Field(min_length=1)
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, str | int | float | bool] = Field(default_factory=dict)
    json_body: Any = Field(default=None, alias="json")
    data: dict[str, Any] | str | None = None
    expected_status: int | list[int] | None = None
    expected_headers: dict[str, str] = Field(default_factory=dict)
    expected_json_contains: dict[str, Any] | None = None
    expected_json_paths: dict[str, Any] = Field(default_factory=dict)
    expected_text_contains: str | None = None
    max_latency_ms: float | None = Field(default=None, gt=0.0)
    timeout_seconds: float | None = Field(default=None, gt=0.0)
    extract: dict[str, str] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)


class ApiEngineOptions(BaseModel):
    """Validated options for ApiEngineAdapter (HTTPX and pytest modes)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "httpx", "pytest"] = "auto"
    base_url: str | None = None
    timeout_seconds: float = Field(default=30.0, gt=0.0)
    verify_ssl: bool = True
    follow_redirects: bool = False
    default_headers: dict[str, str] = Field(default_factory=dict)
    propagate_traceparent: bool = True
    trace_propagate_origins: list[str] = Field(default_factory=list)
    trace_propagate_all: bool = False
    capture_network_evidence: bool = True
    requests: list[ApiRequestSpec] = Field(default_factory=list)
    pytest_paths: list[str] = Field(default_factory=list)
    pytest_args: list[str] = Field(default_factory=list)
    auto_inject_traceparent: bool = True
