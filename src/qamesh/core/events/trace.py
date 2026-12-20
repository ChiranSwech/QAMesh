"""W3C Trace Context (`traceparent` / `tracestate`) utilities for cross-layer correlation."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from typing import Literal

from pydantic import Field, model_validator

from qamesh.core.events.schema_v1 import StrictSchemaModel

TRACEPARENT_HEADER = "traceparent"
TRACESTATE_HEADER = "tracestate"

_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_TRACEPARENT_RE = re.compile(
    r"^(?P<version>[0-9a-f]{2})-(?P<trace_id>[0-9a-f]{32})-"
    r"(?P<span_id>[0-9a-f]{16})-(?P<flags>[0-9a-f]{2})$"
)
_ZERO_TRACE_ID = "0" * 32
_ZERO_SPAN_ID = "0" * 16


def is_valid_trace_id(value: str) -> bool:
    """Return True if value is a valid non-zero 32-char lowercase hex W3C trace ID."""
    return bool(_TRACE_ID_RE.match(value)) and value != _ZERO_TRACE_ID


def is_valid_span_id(value: str) -> bool:
    """Return True if value is a valid non-zero 16-char lowercase hex W3C span ID."""
    return bool(_SPAN_ID_RE.match(value)) and value != _ZERO_SPAN_ID


class TraceContext(StrictSchemaModel):
    """Parsed W3C Trace Context propagating trace_id and span_id across layers."""

    version: Literal["00"] = "00"
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    span_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    trace_flags: str = Field(default="01", pattern=r"^[0-9a-f]{2}$")
    tracestate: str | None = None

    @model_validator(mode="after")
    def _validate_non_zero_ids(self) -> TraceContext:
        if self.trace_id == _ZERO_TRACE_ID:
            raise ValueError("W3C trace_id must not be all zeros")
        if self.span_id == _ZERO_SPAN_ID:
            raise ValueError("W3C span_id must not be all zeros")
        return self

    @property
    def traceparent(self) -> str:
        """Return canonical W3C `traceparent` header string."""
        return f"{self.version}-{self.trace_id}-{self.span_id}-{self.trace_flags}"

    @property
    def sampled(self) -> bool:
        """Return True if the sampled bit (0x01) is enabled in trace_flags."""
        return (int(self.trace_flags, 16) & 0x01) == 0x01

    def to_headers(self) -> dict[str, str]:
        """Return HTTP headers representing this trace context."""
        headers: dict[str, str] = {TRACEPARENT_HEADER: self.traceparent}
        if self.tracestate:
            headers[TRACESTATE_HEADER] = self.tracestate
        return headers


def format_tracestate(run_id: str, *, vendor: str = "qamesh") -> str:
    """Format a valid W3C `tracestate` list-member entry (`<vendor>=run:<run_id>`)."""
    cleaned_vendor = re.sub(r"[^a-z0-9_*/-]", "", vendor.lower()) or "qamesh"
    if not cleaned_vendor[0].isalpha():
        cleaned_vendor = f"q{cleaned_vendor}"
    cleaned_val = re.sub(r"[,=\s]+", "_", run_id.strip()) or "unknown"
    return f"{cleaned_vendor}=run:{cleaned_val}"


def extract_origin(url: str | None) -> str | None:
    """Extract normalized `scheme://host[:port]` origin for HTTP(S) URLs."""
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return None


def should_propagate_trace(
    url: str,
    allowed_origins: set[str],
    propagate_all: bool,
) -> bool:
    """Return True if outgoing HTTP(S) request URL should receive trace headers."""
    origin = extract_origin(url)
    if origin is None:
        return False
    if propagate_all:
        return True
    return origin in allowed_origins


def format_traceparent(trace_id: str, span_id: str, *, sampled: bool = True) -> str:
    """Format a validated W3C `traceparent` header value."""
    if not is_valid_trace_id(trace_id):
        raise ValueError(
            f"Invalid W3C trace_id '{trace_id}': must be 32 non-zero lowercase hex chars"
        )
    if not is_valid_span_id(span_id):
        raise ValueError(
            f"Invalid W3C span_id '{span_id}': must be 16 non-zero lowercase hex chars"
        )
    flags = "01" if sampled else "00"
    return f"00-{trace_id}-{span_id}-{flags}"


def parse_traceparent(header_value: str, *, tracestate: str | None = None) -> TraceContext:
    """Parse and validate a W3C `traceparent` header string."""
    cleaned = header_value.strip()
    match = _TRACEPARENT_RE.match(cleaned)
    if match is None:
        raise ValueError(f"Invalid W3C traceparent header: {header_value!r}")

    version = match.group("version")
    if version != "00":
        raise ValueError(f"Unsupported W3C traceparent version '{version}'")

    return TraceContext(
        version="00",
        trace_id=match.group("trace_id"),
        span_id=match.group("span_id"),
        trace_flags=match.group("flags"),
        tracestate=tracestate.strip() if tracestate else None,
    )


def merge_tracestate(existing: str | None, member: str, *, overwrite_vendor: bool = True) -> str:
    """Merge a W3C `tracestate` member cleanly while preserving foreign vendor entries."""
    new_vendor, _, _ = member.partition("=")
    entries: list[str] = []
    has_vendor = False
    if existing:
        for raw_part in existing.split(","):
            part = raw_part.strip()
            if not part or "=" not in part:
                continue
            key, _, _ = part.partition("=")
            if key.strip() == new_vendor.strip():
                has_vendor = True
                if overwrite_vendor:
                    continue
            entries.append(part)
    if overwrite_vendor or not has_vendor:
        entries.insert(0, member.strip())
    return ",".join(entries[:32])


def inject_traceparent_headers(
    headers: Mapping[str, str] | None,
    trace_id: str,
    span_id: str,
    *,
    sampled: bool = True,
    tracestate: str | None = None,
    overwrite: bool = True,
) -> dict[str, str]:
    """Return a copy of headers with canonical W3C `traceparent` (and optional `tracestate`)."""
    merged: dict[str, str] = {}
    has_traceparent = False
    existing_tracestate_parts: list[str] = []

    if headers:
        for key, val in headers.items():
            lower_key = key.lower()
            if lower_key == TRACEPARENT_HEADER:
                if overwrite:
                    continue
                has_traceparent = True
            elif lower_key == TRACESTATE_HEADER:
                if val and val.strip():
                    existing_tracestate_parts.append(val.strip())
                if tracestate is not None:
                    continue
            merged[key] = val

    if overwrite or not has_traceparent:
        merged[TRACEPARENT_HEADER] = format_traceparent(trace_id, span_id, sampled=sampled)
    if tracestate is not None:
        existing_joined = ",".join(existing_tracestate_parts) if existing_tracestate_parts else None
        merged[TRACESTATE_HEADER] = merge_tracestate(
            existing_joined,
            tracestate,
            overwrite_vendor=overwrite,
        )
    return merged


def extract_traceparent(headers: Mapping[str, str]) -> TraceContext | None:
    """Extract and parse W3C `traceparent` from case-insensitive HTTP headers."""
    traceparent_val: str | None = None
    tracestate_parts: list[str] = []
    for key, val in headers.items():
        lower_key = key.lower()
        if lower_key == TRACEPARENT_HEADER:
            traceparent_val = val
        elif lower_key == TRACESTATE_HEADER and val and val.strip():
            tracestate_parts.append(val.strip())

    if not traceparent_val:
        return None
    tracestate_val = ", ".join(tracestate_parts) if tracestate_parts else None
    try:
        return parse_traceparent(traceparent_val, tracestate=tracestate_val)
    except ValueError:
        return None
