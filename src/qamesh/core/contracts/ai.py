"""Opt-in AI/model and vision analyzer protocols (zero core SDK dependencies)."""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import Field

from qamesh.core.events.schema_v1 import StrictSchemaModel

ProviderType = Literal["llm", "vision", "multimodal"]


class ProviderMetadata(StrictSchemaModel):
    """Descriptive metadata identifying an opt-in AI/VLM provider plugin."""

    name: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$")
    version: str = Field(min_length=1)
    provider_type: ProviderType = "llm"
    description: str = Field(min_length=1)
    capabilities: frozenset[str] = Field(default_factory=frozenset)


class LLMCompletionRequest(StrictSchemaModel):
    """Structured prompt completion request sent to an opt-in ModelProviderAdapter."""

    prompt: str = Field(min_length=1)
    system_prompt: str | None = None
    model: str | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=512, ge=1, le=32768)
    json_mode: bool = False
    timeout_seconds: float | None = Field(default=None, gt=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])


class LLMCompletionResponse(StrictSchemaModel):
    """Structured completion response returned by an opt-in ModelProviderAdapter."""

    text: str
    provider_name: str = Field(min_length=1)
    model: str = Field(min_length=1)
    usage: dict[str, int] = Field(default_factory=dict[str, int])
    latency_ms: float | None = Field(default=None, ge=0.0)
    cost_usd: float | None = Field(default=None, ge=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])


class VisionAnalysisRequest(StrictSchemaModel):
    """Screenshot inspection request sent to an opt-in VisionAnalyzer."""

    image_path: str | None = None
    image_media_type: str = "image/png"
    prompt: str = Field(min_length=1)
    url: str | None = None
    model: str | None = None
    timeout_seconds: float | None = Field(default=None, gt=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])


class VisionFinding(StrictSchemaModel):
    """Single visual defect or layout observation returned by an opt-in VisionAnalyzer."""

    check: str = "vision_analysis"
    severity: Literal["minor", "moderate", "serious", "critical"] = "moderate"
    element: str = "viewport"
    message: str = Field(min_length=1)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class VisionAnalysisResponse(StrictSchemaModel):
    """Structured screenshot evaluation response returned by an opt-in VisionAnalyzer."""

    summary: str
    issues: list[VisionFinding] = Field(default_factory=list[VisionFinding])
    provider_name: str = Field(min_length=1)
    model: str = Field(min_length=1)
    latency_ms: float | None = Field(default=None, ge=0.0)
    cost_usd: float | None = Field(default=None, ge=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict[str, Any])


@runtime_checkable
class ModelProviderAdapter(Protocol):
    """Protocol implemented by opt-in text/JSON LLM providers (never invoked by default)."""

    @property
    def metadata(self) -> ProviderMetadata:
        """Return immutable metadata identifying this model provider."""
        ...

    def validate_config(self, config: dict[str, Any]) -> None:
        """Validate provider configuration before execution starts."""
        ...

    def complete(
        self,
        request: LLMCompletionRequest,
        *,
        config: dict[str, Any] | None = None,
    ) -> LLMCompletionResponse:
        """Execute one model completion against configured provider backend."""
        ...


@runtime_checkable
class VisionAnalyzer(Protocol):
    """Protocol implemented by opt-in vision-language screenshot analyzers."""

    @property
    def metadata(self) -> ProviderMetadata:
        """Return immutable metadata identifying this vision provider."""
        ...

    def validate_config(self, config: dict[str, Any]) -> None:
        """Validate vision provider configuration before execution starts."""
        ...

    def analyze_screenshot(
        self,
        request: VisionAnalysisRequest,
        *,
        config: dict[str, Any] | None = None,
    ) -> VisionAnalysisResponse:
        """Inspect a captured screenshot with an opt-in vision model."""
        ...
