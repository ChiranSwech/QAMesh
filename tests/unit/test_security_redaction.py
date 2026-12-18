"""Unit tests for secret redaction boundaries, MCP policy guards, and HTTP security helpers."""

from __future__ import annotations

import json
import logging
import sqlite3
from io import StringIO
from pathlib import Path

import pytest

from qamesh.core.config import PermissionProfile, redact_secrets, redact_text
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
    redact_event,
)
from qamesh.core.execution import ExecutionPolicy, PermissionDeniedError
from qamesh.core.http_security import (
    is_allowed_host,
    is_allowed_origin,
    is_loopback_host,
    validate_http_bind_security,
    verify_bearer_authorization,
)
from qamesh.core.logging import configure_logging
from qamesh.core.reporting import build_run_report, inspect_failure_event
from qamesh.core.reporting.reports import read_evidence_excerpt
from qamesh.core.storage import SQLiteStore


def test_redact_text_and_secrets_cover_headers_urls_and_idempotency() -> None:
    sample = (
        "GET https://alice:top-secret-pw@api.example.com/v1/pay"
        "?token=tok-secret-1&api_key=ak-secret-2&page=3 "
        "Authorization: Bearer jwt-secret-3 "
        "Alt: Basic dXNlcjpzZWNyZXQ= "
        "X-API-Key: key-secret-4 "
        "Cookie: session=sess-secret-5 "
        "Normal prose: Basic usage guide"
    )
    redacted = redact_text(sample)

    for leaked in (
        "top-secret-pw",
        "tok-secret-1",
        "ak-secret-2",
        "jwt-secret-3",
        "dXNlcjpzZWNyZXQ=",
        "key-secret-4",
        "sess-secret-5",
    ):
        assert leaked not in redacted

    assert "https://alice:***REDACTED***@api.example.com" in redacted
    assert "page=3" in redacted
    assert "Basic usage guide" in redacted
    assert redact_text(redacted) == redacted

    nested = redact_secrets(
        {
            "webhook_url": "https://hooks.example.com/services/T1/B1/secret-part",
            "metadata": [sample, {"client_secret": "cs-secret-9", "label": "ok"}],
        }
    )
    assert nested["webhook_url"] == "***REDACTED***"
    assert nested["metadata"][1]["client_secret"] == "***REDACTED***"
    assert nested["metadata"][1]["label"] == "ok"


def test_logging_redacts_plain_messages_extra_data_and_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Plain-text formatter
    buf_plain = StringIO()
    monkeypatch.setattr("sys.stderr", buf_plain)
    logger = configure_logging(level="INFO", json_format=False)
    logger.info(
        "Calling https://bot:plain-pw@svc.test/api?token=plain-tok Bearer plain-jwt",
        extra={"extra_data": {"api_token": "plain-extra-sec"}},
    )
    try:
        raise RuntimeError("Upstream failed at https://u:exc-pw@svc.test?api_key=exc-ak")
    except RuntimeError:
        logger.exception("Request crashed")

    plain_out = buf_plain.getvalue()
    for secret in ("plain-pw", "plain-tok", "plain-jwt", "plain-extra-sec", "exc-pw", "exc-ak"):
        assert secret not in plain_out
    assert "***REDACTED***" in plain_out

    # JSON formatter
    buf_json = StringIO()
    monkeypatch.setattr("sys.stderr", buf_json)
    json_logger = configure_logging(level="INFO", json_format=True)
    try:
        raise ValueError("Authorization: Basic am9objpzZWNyZXRwYXNz")
    except ValueError:
        json_logger.exception("Failure for token Bearer json-jwt-secret")

    lines = [json.loads(line) for line in buf_json.getvalue().strip().splitlines()]
    assert len(lines) == 1
    assert "json-jwt-secret" not in lines[0]["message"]
    assert "am9objpzZWNyZXRwYXNz" not in lines[0]["exception"]

    # Reset root qamesh logger handlers cleanly after test
    for handler in list(logging.getLogger("qamesh").handlers):
        logging.getLogger("qamesh").removeHandler(handler)


def test_sqlite_and_report_redact_events_errors_and_plaintext_excerpts(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"
    log_file.write_text(
        "HEAD Authorization: Basic YWRtaW46cGFzc3dvcmQ=\n"
        "URL https://svc:log-pw@example.com/hook?api_key=log-key-123\n",
        encoding="utf-8",
    )

    ev = EventSchemaV1(
        run_id="run-sec-1",
        engine_name="api",
        layer=LayerType.API,
        suite_name="auth",
        test_case="test_secret_handling",
        status=EventStatus.FAILED,
        device_info={"auth_token": "dev-secret-1"},
        evidence=[
            EvidenceRef(
                kind=EvidenceKind.LOG,
                path=str(log_file),
                media_type="text/plain",
                description="Log with Bearer desc-secret-2",
                metadata={"x_api_key": "ev-meta-secret-3"},
            )
        ],
        error=ExecutionError(
            error_type="HTTPError",
            message="500 from https://u:err-pw@example.com/pay?token=err-tok-4",
            stack_trace="Header: Bearer stack-secret-5",
            details={"password": "detail-secret-6"},
        ),
        metadata={"note": "Authorization: Bearer meta-secret-7"},
    )
    original_fp = ev.error_fingerprint

    # Fingerprint must be preserved after redaction
    redacted_ev = redact_event(ev)
    assert redacted_ev.error_fingerprint == original_fp

    store = SQLiteStore(tmp_path / "sec.db")
    store.initialize()
    try:
        store.create_run(
            RunRecord(
                run_id="run-sec-1",
                project_name="sec",
                engines=["api"],
                status=RunStatus.FAILED,
                total_events=1,
                failed_events=1,
                metadata={"webhook": "https://hooks.slack.test/T/B/secret-wh"},
            )
        )
        store.save_events([ev])

        # Verify raw SQLite columns on disk hold zero secrets
        conn = sqlite3.connect(tmp_path / "sec.db")
        raw_rows = str(conn.execute("SELECT * FROM events").fetchall()) + str(
            conn.execute("SELECT * FROM runs").fetchall()
        )
        conn.close()
        for secret in (
            "dev-secret-1",
            "desc-secret-2",
            "ev-meta-secret-3",
            "err-pw",
            "err-tok-4",
            "stack-secret-5",
            "detail-secret-6",
            "meta-secret-7",
            "secret-wh",
        ):
            assert secret not in raw_rows

        excerpt = read_evidence_excerpt(ev.evidence[0])
        assert excerpt.excerpt is not None
        assert "YWRtaW46cGFzc3dvcmQ=" not in excerpt.excerpt
        assert "log-pw" not in excerpt.excerpt
        assert "log-key-123" not in excerpt.excerpt
        assert "***REDACTED***" in excerpt.excerpt

        inspection = inspect_failure_event(store, run_id="run-sec-1", event_id=ev.event_id)
        assert inspection.confirmed_facts["error_fingerprint"] == original_fp
        assert "err-tok-4" not in str(inspection.confirmed_facts["error_message"])
        assert "log-key-123" not in str(inspection.evidence_excerpts[0].excerpt)

        report = build_run_report(store.get_run("run-sec-1"), store.list_events("run-sec-1"))  # type: ignore[arg-type]
        assert "err-pw" not in report.failure_clusters[0].message
    finally:
        store.close()


def test_execution_policy_blocks_restricted_command_overrides() -> None:
    policy = ExecutionPolicy(permission_profile=PermissionProfile.EXECUTE)
    policy.validate_options_override(
        {"dummy": {"scenario": "pass"}, "api": {"base_url": "http://127.0.0.1"}}
    )

    for restricted_key in (
        "ts_command",
        "k6_command",
        "k6_binary",
        "pa11y_command",
        "promptfoo_command",
        "mobilecli_binary",
        "daemon_args",
        "executable_path",
    ):
        with pytest.raises(PermissionDeniedError):
            policy.validate_options_override(
                {"eng": {"nested": {restricted_key: ["echo", "pwn"]}}},
                operation="run_suite",
            )

    permissive = ExecutionPolicy(
        permission_profile=PermissionProfile.EXECUTE,
        allow_command_overrides=True,
    )
    permissive.validate_options_override({"k6": {"k6_command": ["k6"]}})


def test_http_bind_and_request_security_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("[::1]") is True
    assert is_loopback_host("0.0.0.0") is False

    monkeypatch.delenv("QAMESH_SERVER_TOKEN", raising=False)
    assert validate_http_bind_security(host="127.0.0.1") is None

    with pytest.raises(ValueError, match="Refusing to bind"):
        validate_http_bind_security(host="0.0.0.0")

    with pytest.raises(ValueError, match="Host allowlist"):
        validate_http_bind_security(host="0.0.0.0", auth_token="tok-123")

    assert (
        validate_http_bind_security(
            host="0.0.0.0",
            auth_token="tok-123",
            allowed_hosts=("app.internal",),
        )
        == "tok-123"
    )
    assert (
        validate_http_bind_security(
            host="0.0.0.0",
            allow_insecure_remote=True,
            allowed_hosts=("app.internal",),
        )
        is None
    )

    monkeypatch.setenv("QAMESH_SERVER_TOKEN", "env-tok-999")
    assert (
        validate_http_bind_security(host="0.0.0.0", allowed_hosts=("app.internal",))
        == "env-tok-999"
    )

    assert verify_bearer_authorization("Bearer env-tok-999", "env-tok-999") is True
    assert verify_bearer_authorization("bearer env-tok-999", "env-tok-999") is True
    assert verify_bearer_authorization("Bearer wrong", "env-tok-999") is False
    assert verify_bearer_authorization("Basic dXNlcjpwYXNz", "env-tok-999") is False
    assert verify_bearer_authorization(None, "env-tok-999") is False

    assert is_allowed_host("127.0.0.1:8780", bound_host="127.0.0.1") is True
    assert is_allowed_host("evil.example:8780", bound_host="127.0.0.1") is False
    # Wildcard remote bindings MUST fail closed without an explicit allowlist
    assert is_allowed_host("app.internal:8780", bound_host="0.0.0.0") is False
    assert (
        is_allowed_host(
            "app.internal:8780",
            bound_host="0.0.0.0",
            extra_allowed_hosts=("app.internal",),
        )
        is True
    )

    assert is_allowed_origin(None, host_header="127.0.0.1:8780", bound_host="127.0.0.1") is True
    assert (
        is_allowed_origin(
            "http://127.0.0.1:8780",
            host_header="127.0.0.1:8780",
            bound_host="127.0.0.1",
        )
        is True
    )
    assert (
        is_allowed_origin(
            "https://evil.example",
            host_header="127.0.0.1:8780",
            bound_host="127.0.0.1",
        )
        is False
    )
    assert (
        is_allowed_origin(
            "https://ui.acme.test",
            host_header="api.acme.test:8780",
            bound_host="0.0.0.0",
            extra_allowed_origins=("https://ui.acme.test",),
        )
        is True
    )
