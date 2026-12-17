"""HTTPX traceparent propagation and redacted network evidence helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from qamesh.core.config.loader import REDACTED_VALUE, is_sensitive_key, redact_secrets, redact_text
from qamesh.core.events.trace import (
    TRACEPARENT_HEADER,
    TRACESTATE_HEADER,
    extract_traceparent,
    format_traceparent,
    format_tracestate,
)

if TYPE_CHECKING:
    import httpx

SENSITIVE_HTTP_HEADERS: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-auth-token",
        "x-csrf-token",
    }
)


def redact_http_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of HTTP headers with auth tokens, cookies, and API keys masked."""
    sanitized: dict[str, str] = {}
    for key, val in headers.items():
        lower = key.lower()
        if lower in SENSITIVE_HTTP_HEADERS or is_sensitive_key(key):
            sanitized[key] = REDACTED_VALUE if val else val
        else:
            sanitized[key] = val
    return sanitized


def build_httpx_trace_headers(
    trace_id: str,
    span_id: str,
    *,
    run_id: str | None = None,
    sampled: bool = True,
) -> dict[str, str]:
    """Build W3C traceparent/tracestate headers for outgoing HTTPX requests."""
    headers: dict[str, str] = {
        TRACEPARENT_HEADER: format_traceparent(trace_id, span_id, sampled=sampled),
    }
    if run_id:
        headers[TRACESTATE_HEADER] = format_tracestate(run_id)
    return headers


def summarize_httpx_exchange(
    request: httpx.Request,
    response: httpx.Response,
    *,
    elapsed_ms: float,
    body_preview_limit: int = 2048,
) -> dict[str, Any]:
    """Create a secret-redacted serializable summary of an HTTPX request/response."""
    req_headers = redact_http_headers(dict(request.headers))
    resp_headers = redact_http_headers(dict(response.headers))
    req_trace = extract_traceparent(request.headers)
    resp_trace = extract_traceparent(response.headers)

    body_preview: Any = None
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type.lower():
        try:
            body_preview = redact_secrets(response.json())
        except Exception:
            body_preview = redact_text(response.text[:body_preview_limit])
    elif content_type.startswith("text/"):
        body_preview = redact_text(response.text[:body_preview_limit])

    return {
        "method": request.method,
        "url": redact_text(str(request.url)),
        "request_headers": req_headers,
        "request_traceparent": req_trace.traceparent if req_trace else None,
        "status_code": response.status_code,
        "elapsed_ms": round(elapsed_ms, 3),
        "response_headers": resp_headers,
        "response_traceparent": resp_trace.traceparent if resp_trace else None,
        "response_body": body_preview,
    }


def create_traced_client(
    *,
    trace_id: str,
    span_id: str,
    run_id: str | None = None,
    base_url: str | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
    verify: bool = True,
    follow_redirects: bool = False,
) -> httpx.Client:
    """Create a synchronous httpx.Client preconfigured with W3C traceparent injection."""
    import httpx

    merged_headers = dict(headers or {})
    trace_headers = build_httpx_trace_headers(trace_id, span_id, run_id=run_id)

    def _inject_trace(request: httpx.Request) -> None:
        if TRACEPARENT_HEADER not in request.headers:
            request.headers[TRACEPARENT_HEADER] = trace_headers[TRACEPARENT_HEADER]
        if TRACESTATE_HEADER in trace_headers and TRACESTATE_HEADER not in request.headers:
            request.headers[TRACESTATE_HEADER] = trace_headers[TRACESTATE_HEADER]

    client_kwargs: dict[str, Any] = {
        "headers": merged_headers,
        "timeout": timeout,
        "verify": verify,
        "follow_redirects": follow_redirects,
        "event_hooks": {"request": [_inject_trace]},
    }
    if base_url:
        client_kwargs["base_url"] = base_url
    return httpx.Client(**client_kwargs)


def create_traced_async_client(
    *,
    trace_id: str,
    span_id: str,
    run_id: str | None = None,
    base_url: str | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
    verify: bool = True,
    follow_redirects: bool = False,
) -> httpx.AsyncClient:
    """Create an async httpx.AsyncClient preconfigured with W3C traceparent injection."""
    import httpx

    merged_headers = dict(headers or {})
    trace_headers = build_httpx_trace_headers(trace_id, span_id, run_id=run_id)

    async def _inject_trace(request: httpx.Request) -> None:
        if TRACEPARENT_HEADER not in request.headers:
            request.headers[TRACEPARENT_HEADER] = trace_headers[TRACEPARENT_HEADER]
        if TRACESTATE_HEADER in trace_headers and TRACESTATE_HEADER not in request.headers:
            request.headers[TRACESTATE_HEADER] = trace_headers[TRACESTATE_HEADER]

    client_kwargs: dict[str, Any] = {
        "headers": merged_headers,
        "timeout": timeout,
        "verify": verify,
        "follow_redirects": follow_redirects,
        "event_hooks": {"request": [_inject_trace]},
    }
    if base_url:
        client_kwargs["base_url"] = base_url
    return httpx.AsyncClient(**client_kwargs)
