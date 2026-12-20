"""Unit tests for Phase 1 API/Playwright config validation, TS bridge, and runner selection."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from qamesh.core.config import EngineInstanceConfig, ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.contracts import ExecutionRequest
from qamesh.core.events import EventStatus, EvidenceKind, new_trace_id
from qamesh.core.execution import ExecutionRunner, ExecutionRunnerError
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.api import ApiEngineAdapter, ApiEngineOptions
from qamesh.engines.api.models import ApiRequestSpec
from qamesh.engines.dummy import DummyEnginePlugin
from qamesh.engines.playwright import PlaywrightEngineOptions, normalize_playwright_json_report


def test_api_and_playwright_options_validation() -> None:
    api_opts = ApiEngineOptions.model_validate(
        {
            "mode": "httpx",
            "base_url": "http://127.0.0.1:8000",
            "requests": [
                {
                    "name": "create_item",
                    "method": "POST",
                    "url": "/items",
                    "json": {"name": "bolt"},
                    "expected_status": 201,
                }
            ],
        }
    )
    assert api_opts.requests[0].json_body == {"name": "bolt"}

    with pytest.raises(ValidationError):
        ApiEngineOptions.model_validate({"unknown_key": 123})

    pw_opts = PlaywrightEngineOptions.model_validate(
        {
            "mode": "native",
            "browser": "chromium",
            "scenarios": [
                {
                    "name": "smoke",
                    "actions": [
                        {"action": "goto", "url": "http://127.0.0.1:8000"},
                        {"action": "assert_visible", "selector": "h1"},
                    ],
                }
            ],
        }
    )
    assert pw_opts.scenarios[0].actions[0].action == "goto"

    with pytest.raises(ValidationError):
        PlaywrightEngineOptions.model_validate(
            {
                "scenarios": [
                    {
                        "name": "missing_url",
                        "actions": [{"action": "goto"}],
                    }
                ]
            }
        )


def test_normalize_playwright_json_report_handles_nested_suites_and_attachments(
    tmp_path: Path,
) -> None:
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    trace = tmp_path / "trace.zip"
    trace.write_bytes(b"PK\x03\x04")

    report = {
        "suites": [
            {
                "title": "checkout.spec.ts",
                "file": "e2e/checkout.spec.ts",
                "suites": [
                    {
                        "title": "Cart flow",
                        "specs": [
                            {
                                "title": "adds item",
                                "file": "e2e/checkout.spec.ts",
                                "tags": ["@smoke"],
                                "tests": [
                                    {
                                        "projectName": "chromium",
                                        "status": "flaky",
                                        "results": [
                                            {"status": "failed", "duration": 200},
                                            {
                                                "status": "passed",
                                                "duration": 150,
                                                "startTime": "2026-02-01T12:00:00.000Z",
                                                "attachments": [
                                                    {
                                                        "name": "trace",
                                                        "contentType": "application/zip",
                                                        "path": "trace.zip",
                                                    }
                                                ],
                                            },
                                        ],
                                    }
                                ],
                            },
                            {
                                "title": "rejects empty card",
                                "file": "e2e/checkout.spec.ts",
                                "tests": [
                                    {
                                        "projectName": "chromium",
                                        "status": "unexpected",
                                        "results": [
                                            {
                                                "status": "failed",
                                                "duration": 320,
                                                "startTime": "2026-02-01T12:01:00.000Z",
                                                "error": {
                                                    "message": "\x1b[31mExpected visible\x1b[39m",
                                                    "stack": "Error: Expected visible\n at spec:10",
                                                },
                                                "attachments": [
                                                    {
                                                        "name": "screenshot",
                                                        "contentType": "image/png",
                                                        "path": str(shot),
                                                    }
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            },
                        ],
                    }
                ],
            }
        ],
        "errors": [{"message": "Global setup warning"}],
    }

    req = ExecutionRequest(run_id="run_ts_1", trace_id=new_trace_id(), suite_name="default")
    events = normalize_playwright_json_report(report, request=req, base_dir=tmp_path)

    assert len(events) == 3
    flaky_ev, fail_ev, err_ev = events

    assert flaky_ev.status == EventStatus.PASSED
    assert "flaky" in flaky_ev.tags
    assert "smoke" in flaky_ev.tags
    assert flaky_ev.metrics["retries"] == 1.0
    assert flaky_ev.evidence[0].kind == EvidenceKind.TRACE
    assert flaky_ev.evidence[0].sha256 is not None

    assert fail_ev.status == EventStatus.FAILED
    assert fail_ev.error is not None
    assert fail_ev.error.message == "Expected visible"
    assert fail_ev.evidence[0].kind == EvidenceKind.SCREENSHOT
    assert fail_ev.evidence[0].sha256 is not None

    assert err_ev.status == EventStatus.ERROR
    assert err_ev.test_case == "playwright::runner_error"


def test_resolve_engines_respects_configured_engines_and_rejects_unconfigured_empty(
    tmp_path: Path,
    sqlite_store: SQLiteStore,
) -> None:
    registry = PluginRegistry()
    registry.register_plugin(DummyEnginePlugin(), name="dummy")

    empty_cfg = QAMeshConfig(
        storage=StorageConfig(sqlite_path=tmp_path / "db.sqlite"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    runner_empty = ExecutionRunner(config=empty_cfg, registry=registry, store=sqlite_store)
    with pytest.raises(ExecutionRunnerError):
        runner_empty.resolve_engines()

    explicit_cfg = QAMeshConfig(
        storage=StorageConfig(sqlite_path=tmp_path / "db.sqlite"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
        engines={"dummy": EngineInstanceConfig(enabled=True)},
    )
    runner_cfg = ExecutionRunner(config=explicit_cfg, registry=registry, store=sqlite_store)
    resolved = runner_cfg.resolve_engines()
    assert [a.metadata.name for a in resolved] == ["dummy"]


def test_api_assertion_interpolates_extracted_variables() -> None:
    spec = ApiRequestSpec.model_validate(
        {
            "name": "get_order",
            "method": "GET",
            "url": "/api/orders/{order_id}",
            "expected_status": 200,
            "expected_headers": {"X-Order-Id": "{order_id}"},
            "expected_json_contains": {"order_id": "{order_id}", "status": "confirmed"},
            "expected_json_paths": {"order_id": "{order_id}", "details.code": {"equals": "{code}"}},
            "expected_text_contains": "order:{order_id}",
        }
    )
    resp = httpx.Response(
        200,
        headers={"X-Order-Id": "ord-42"},
        content=json.dumps(
            {"order_id": "ord-42", "status": "confirmed", "details": {"code": "order:ord-42"}}
        ).encode("utf-8"),
    )
    failures = ApiEngineAdapter._evaluate_assertions(
        spec,
        resp,
        12.0,
        variables={"order_id": "ord-42", "code": "order:ord-42"},
    )
    assert failures == []
