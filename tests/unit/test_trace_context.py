"""Unit tests for W3C Trace Context (traceparent/tracestate) helpers."""

from __future__ import annotations

import pytest

from qamesh.core.events import (
    TraceContext,
    extract_traceparent,
    format_traceparent,
    inject_traceparent_headers,
    is_valid_span_id,
    is_valid_trace_id,
    new_span_id,
    new_trace_id,
    parse_traceparent,
)


def test_format_and_parse_traceparent_roundtrip() -> None:
    trace_id = new_trace_id()
    span_id = new_span_id()
    assert is_valid_trace_id(trace_id)
    assert is_valid_span_id(span_id)

    header = format_traceparent(trace_id, span_id, sampled=True)
    assert header == f"00-{trace_id}-{span_id}-01"

    parsed = parse_traceparent(header, tracestate="qamesh=run:abc")
    assert isinstance(parsed, TraceContext)
    assert parsed.trace_id == trace_id
    assert parsed.span_id == span_id
    assert parsed.sampled is True
    assert parsed.to_headers() == {
        "traceparent": header,
        "tracestate": "qamesh=run:abc",
    }


def test_traceparent_validation_rejects_invalid_and_zero_ids() -> None:
    assert not is_valid_trace_id("0" * 32)
    assert not is_valid_trace_id("ABCD" * 8)
    assert not is_valid_span_id("0" * 16)

    with pytest.raises(ValueError):
        format_traceparent("0" * 32, new_span_id())

    with pytest.raises(ValueError):
        parse_traceparent("01-" + ("a" * 32) + "-" + ("b" * 16) + "-01")

    with pytest.raises(ValueError):
        parse_traceparent("00-" + ("0" * 32) + "-" + ("b" * 16) + "-01")

    with pytest.raises(ValueError):
        parse_traceparent("not-a-traceparent")


def test_inject_and_extract_traceparent_headers_case_insensitive() -> None:
    trace_id = "a" * 32
    span_id = "b" * 16

    injected = inject_traceparent_headers(
        {"X-Custom": "1", "Traceparent": "00-" + ("c" * 32) + "-" + ("d" * 16) + "-01"},
        trace_id,
        span_id,
        overwrite=False,
    )
    assert injected["X-Custom"] == "1"
    assert injected["Traceparent"].startswith("00-" + ("c" * 32))
    assert "traceparent" not in injected

    overwritten = inject_traceparent_headers(
        {"Traceparent": "00-" + ("c" * 32) + "-" + ("d" * 16) + "-01"},
        trace_id,
        span_id,
        tracestate="qamesh=run:r1",
        overwrite=True,
    )
    assert overwritten["traceparent"] == f"00-{trace_id}-{span_id}-01"
    assert overwritten["tracestate"] == "qamesh=run:r1"
    assert "Traceparent" not in overwritten

    extracted = extract_traceparent({"TRACEPARENT": overwritten["traceparent"]})
    assert extracted is not None
    assert extracted.trace_id == trace_id
    assert extracted.span_id == span_id
    assert extract_traceparent({"traceparent": "malformed"}) is None
