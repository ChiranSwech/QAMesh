"""Pydantic models for unified AI/LLM evaluation results and engine options."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvalMetricScore(BaseModel):
    """Individual normalized evaluation metric score inside an EvalResultRecord."""

    model_config = ConfigDict(extra="forbid")

    metric_name: str = Field(min_length=1)
    score: float
    threshold: float | None = None
    passed: bool
    reason: str | None = None


class EvalResultRecord(BaseModel):
    """Canonical unified EvalResult shared across DeepEval, Ragas, Promptfoo, and custom evals."""

    model_config = ConfigDict(extra="forbid")

    framework: str = Field(min_length=1)
    case_name: str = Field(min_length=1)
    overall_score: float
    passed: bool
    metrics: list[EvalMetricScore] = Field(default_factory=list)
    latency_ms: float | None = Field(default=None, ge=0.0)
    cost_usd: float | None = Field(default=None, ge=0.0)
    model_name: str | None = None
    evaluation_mode: Literal["deterministic", "report_import", "promptfoo_cli", "llm_provider"] = (
        "deterministic"
    )
    prompt: str | None = None
    actual_output: str | None = None
    expected_output: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvalCaseSpec(BaseModel):
    """Declarative AI evaluation test case."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    framework: Literal["deepeval", "ragas", "promptfoo", "deterministic"] = "deterministic"
    prompt: str = Field(min_length=1)
    actual_output: str | None = None
    expected_output: str | None = None
    retrieval_context: list[str] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)
    min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    model_name: str | None = None
    tags: list[str] = Field(default_factory=list)


class EvalsEngineOptions(BaseModel):
    """Validated options for EvalsEngineAdapter."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "deepeval", "ragas", "promptfoo", "deterministic", "llm_provider"] = (
        "auto"
    )
    cases: list[EvalCaseSpec] = Field(default_factory=list)
    deepeval_report_path: str | None = None
    ragas_report_path: str | None = None
    promptfoo_config: str | None = None
    promptfoo_report_path: str | None = None
    promptfoo_command: list[str] | None = None
    promptfoo_args: list[str] = Field(default_factory=list)
    pass_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    ai_provider: str | None = None
    ai_rubric: str | None = None
