"""QAMesh API engine adapter (HTTPX and pytest)."""

from qamesh.engines.api.adapter import ApiEngineAdapter, ApiEnginePlugin
from qamesh.engines.api.client import (
    build_httpx_trace_headers,
    create_traced_async_client,
    create_traced_client,
    redact_http_headers,
)
from qamesh.engines.api.models import ApiEngineOptions, ApiRequestSpec

__all__ = [
    "ApiEngineAdapter",
    "ApiEngineOptions",
    "ApiEnginePlugin",
    "ApiRequestSpec",
    "build_httpx_trace_headers",
    "create_traced_async_client",
    "create_traced_client",
    "redact_http_headers",
]
