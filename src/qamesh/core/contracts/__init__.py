"""Core adapter and plugin contracts for QAMesh."""

from qamesh.core.contracts.ai import (
    LLMCompletionRequest,
    LLMCompletionResponse,
    ModelProviderAdapter,
    ProviderMetadata,
    ProviderType,
    VisionAnalysisRequest,
    VisionAnalysisResponse,
    VisionAnalyzer,
    VisionFinding,
)
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    EventCallback,
    ExecutionRequest,
    SessionLock,
)
from qamesh.core.contracts.notifier import (
    NotificationPayload,
    NotifierMetadata,
    NotifierPlugin,
)

__all__ = [
    "EngineAdapter",
    "EngineCapability",
    "EngineContext",
    "EngineMetadata",
    "EngineResult",
    "EventCallback",
    "ExecutionRequest",
    "LLMCompletionRequest",
    "LLMCompletionResponse",
    "ModelProviderAdapter",
    "NotificationPayload",
    "NotifierMetadata",
    "NotifierPlugin",
    "ProviderMetadata",
    "ProviderType",
    "SessionLock",
    "VisionAnalysisRequest",
    "VisionAnalysisResponse",
    "VisionAnalyzer",
    "VisionFinding",
]
