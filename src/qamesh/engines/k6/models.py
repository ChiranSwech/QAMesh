"""Pydantic models for Grafana k6 performance test profiles and SLA gates."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class K6SLAThreshold(BaseModel):
    """Deterministic SLA threshold evaluated against parsed k6 metrics."""

    model_config = ConfigDict(extra="forbid")

    metric: str = Field(min_length=1)
    op: Literal["lt", "lte", "gt", "gte", "eq"] = "lte"
    target: float
    description: str | None = None


class K6ProfileSpec(BaseModel):
    """Individual k6 execution profile targeting a script or HTTP endpoint."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    script_path: str | None = None
    inline_script: str | None = None
    target_url: str | None = None
    vus: int = Field(default=5, ge=1)
    duration: str = "5s"
    stages: list[dict[str, Any]] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    thresholds: list[K6SLAThreshold] = Field(default_factory=list)
    k6_args: list[str] = Field(default_factory=list)


class K6EngineOptions(BaseModel):
    """Validated options for K6EngineAdapter."""

    model_config = ConfigDict(extra="forbid")

    k6_binary: str = "k6"
    k6_command: list[str] | None = None
    base_url: str | None = None
    propagate_traceparent: bool = True
    capture_timeseries: bool = True
    profiles: list[K6ProfileSpec] = Field(default_factory=list)
    global_thresholds: list[K6SLAThreshold] = Field(default_factory=list)
