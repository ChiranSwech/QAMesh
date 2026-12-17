"""Public QAMesh Plugin SDK for building & verifying third-party engines and notifiers."""

from qamesh.core.contracts import (
    EngineAdapter,
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
    NotificationPayload,
    NotifierMetadata,
    NotifierPlugin,
)
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunStatus,
)
from qamesh.core.plugins import hookimpl
from qamesh.sdk.scaffold import scaffold_plugin_project
from qamesh.sdk.testing import (
    verify_engine_adapter_contract,
    verify_notifier_plugin_contract,
)

__all__ = [
    "EngineAdapter",
    "EngineCapability",
    "EngineContext",
    "EngineMetadata",
    "EngineResult",
    "EventSchemaV1",
    "EventStatus",
    "EvidenceKind",
    "EvidenceRef",
    "ExecutionError",
    "ExecutionRequest",
    "LayerType",
    "NotificationPayload",
    "NotifierMetadata",
    "NotifierPlugin",
    "RunStatus",
    "hookimpl",
    "scaffold_plugin_project",
    "verify_engine_adapter_contract",
    "verify_notifier_plugin_contract",
]
