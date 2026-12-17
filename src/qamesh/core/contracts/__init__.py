"""Core adapter and plugin contracts for QAMesh."""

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
    "NotificationPayload",
    "NotifierMetadata",
    "NotifierPlugin",
    "SessionLock",
]
