"""Opt-in live sandbox smoke tests for external suites and test-management services.

These tests execute ZERO mocks against real external suites and management APIs.
Run explicitly when sandbox credentials and target suites are configured:

    pytest -o addopts="-ra --strict-markers" -m sandbox_smoke -v

Set ``QAMESH_REQUIRE_SANDBOX_SMOKE=1`` in CI to fail instead of skipping when any
required environment variable is missing.

Environment variables:
  Selenium:
    - QAMESH_SANDBOX_SELENIUM_COMMAND   (e.g. "pytest tests_sel --junitxml=out.xml")
    - QAMESH_SANDBOX_SELENIUM_JUNIT     (relative glob under working dir, e.g. "out.xml")
    - QAMESH_SANDBOX_SELENIUM_CWD       (optional working directory, default ".")
  Appium:
    - QAMESH_SANDBOX_APPIUM_COMMAND     (shell-style command running a real Appium suite)
    - QAMESH_SANDBOX_APPIUM_JUNIT       (relative glob under working dir)
    - QAMESH_SANDBOX_APPIUM_CWD         (optional working directory, default ".")
  Cypress:
    - QAMESH_SANDBOX_CYPRESS_COMMAND    (shell-style command running a real Cypress suite)
    - QAMESH_SANDBOX_CYPRESS_JUNIT      (relative glob under working dir)
    - QAMESH_SANDBOX_CYPRESS_CWD        (optional working directory, default ".")
  Robot Framework:
    - QAMESH_SANDBOX_ROBOT_COMMAND      (shell-style command running a real Robot suite)
    - QAMESH_SANDBOX_ROBOT_XUNIT        (relative glob under working dir)
    - QAMESH_SANDBOX_ROBOT_CWD          (optional working directory, default ".")
  Xray Cloud:
    - QAMESH_SANDBOX_XRAY_CLIENT_ID
    - QAMESH_SANDBOX_XRAY_CLIENT_SECRET
    - QAMESH_SANDBOX_XRAY_PROJECT_KEY
    - QAMESH_SANDBOX_XRAY_TEST_KEY      (existing Jira/Xray Test key, e.g. "QA-123")
    - QAMESH_SANDBOX_XRAY_BASE_URL      (optional, default "https://xray.cloud.getxray.app")
    - QAMESH_SANDBOX_XRAY_EXECUTION_KEY (optional existing Test Execution key)
  TestRail:
    - QAMESH_SANDBOX_TESTRAIL_URL       (e.g. "https://example.testrail.io")
    - QAMESH_SANDBOX_TESTRAIL_USERNAME
    - QAMESH_SANDBOX_TESTRAIL_API_KEY
    - QAMESH_SANDBOX_TESTRAIL_RUN_ID    (integer ID of an existing sandbox run)
    - QAMESH_SANDBOX_TESTRAIL_CASE_ID   (integer ID of an existing case in that run)
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.contracts.engine import EngineContext, ExecutionRequest
from qamesh.core.contracts.notifier import NotificationPayload
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.engines.appium.adapter import AppiumEngineAdapter
from qamesh.engines.cypress.adapter import CypressEngineAdapter
from qamesh.engines.robotframework.adapter import RobotFrameworkEngineAdapter
from qamesh.engines.selenium.adapter import SeleniumEngineAdapter
from qamesh.notifiers.testrail import TestRailNotifier
from qamesh.notifiers.xray import XrayNotifier


def _require_env(names: list[str], label: str) -> dict[str, str]:
    missing = [name for name in names if not os.environ.get(name, "").strip()]
    if missing:
        msg = f"{label} sandbox smoke skipped; missing env var(s): {', '.join(missing)}"
        if os.environ.get("QAMESH_REQUIRE_SANDBOX_SMOKE") == "1":
            pytest.fail(msg)
        pytest.skip(msg)
    return {name: os.environ[name].strip() for name in names}


def _sample_run_and_event(
    *,
    engine_name: str,
    layer: LayerType,
    metadata: dict[str, Any],
) -> tuple[RunRecord, EventSchemaV1]:
    trace_id = new_trace_id()
    run = RunRecord(
        run_id=f"sandbox_{engine_name}",
        project_name="qamesh-sandbox-smoke",
        environment="sandbox",
        engines=[engine_name],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        total_events=1,
        passed_events=1,
    )
    event = EventSchemaV1(
        run_id=run.run_id,
        trace_id=trace_id,
        engine_name=engine_name,
        layer=layer,
        suite_name="sandbox_smoke",
        test_case="smoke_check",
        status=EventStatus.PASSED,
        duration_ms=1250.0,
        environment="sandbox",
        metadata=metadata,
    )
    return run, event


@pytest.mark.sandbox_smoke
def test_selenium_real_suite_smoke(tmp_path: Path) -> None:
    env = _require_env(
        ["QAMESH_SANDBOX_SELENIUM_COMMAND", "QAMESH_SANDBOX_SELENIUM_JUNIT"],
        "Selenium",
    )
    cwd = os.environ.get("QAMESH_SANDBOX_SELENIUM_CWD", ".").strip() or "."
    adapter = SeleniumEngineAdapter()
    ctx = EngineContext(
        run_id="sandbox_selenium",
        trace_id=new_trace_id(),
        project_name="qamesh-sandbox-smoke",
        environment="sandbox",
        artifacts_dir=tmp_path / "artifacts",
    )
    req = ExecutionRequest(
        run_id=ctx.run_id,
        trace_id=ctx.trace_id,
        suite_name="selenium_sandbox",
        options={
            "command": shlex.split(env["QAMESH_SANDBOX_SELENIUM_COMMAND"]),
            "report_globs": [env["QAMESH_SANDBOX_SELENIUM_JUNIT"]],
            "working_dir": cwd,
        },
    )
    adapter.setup(ctx)
    try:
        result = adapter.execute(req, ctx)
    finally:
        adapter.teardown(ctx)

    assert len(result.events) >= 1
    assert all(ev.engine_name == "selenium" and ev.layer == LayerType.WEB for ev in result.events)
    assert result.status in {RunStatus.PASSED, RunStatus.FAILED}


@pytest.mark.sandbox_smoke
def test_appium_real_setup_smoke(tmp_path: Path) -> None:
    env = _require_env(
        ["QAMESH_SANDBOX_APPIUM_COMMAND", "QAMESH_SANDBOX_APPIUM_JUNIT"],
        "Appium",
    )
    cwd = os.environ.get("QAMESH_SANDBOX_APPIUM_CWD", ".").strip() or "."
    adapter = AppiumEngineAdapter()
    ctx = EngineContext(
        run_id="sandbox_appium",
        trace_id=new_trace_id(),
        project_name="qamesh-sandbox-smoke",
        environment="sandbox",
        artifacts_dir=tmp_path / "artifacts",
    )
    req = ExecutionRequest(
        run_id=ctx.run_id,
        trace_id=ctx.trace_id,
        suite_name="appium_sandbox",
        options={
            "command": shlex.split(env["QAMESH_SANDBOX_APPIUM_COMMAND"]),
            "report_globs": [env["QAMESH_SANDBOX_APPIUM_JUNIT"]],
            "working_dir": cwd,
        },
    )
    adapter.setup(ctx)
    try:
        result = adapter.execute(req, ctx)
    finally:
        adapter.teardown(ctx)

    assert len(result.events) >= 1
    assert all(ev.engine_name == "appium" and ev.layer == LayerType.MOBILE for ev in result.events)
    assert result.status in {RunStatus.PASSED, RunStatus.FAILED}


@pytest.mark.sandbox_smoke
def test_cypress_real_suite_smoke(tmp_path: Path) -> None:
    env = _require_env(
        ["QAMESH_SANDBOX_CYPRESS_COMMAND", "QAMESH_SANDBOX_CYPRESS_JUNIT"],
        "Cypress",
    )
    cwd = os.environ.get("QAMESH_SANDBOX_CYPRESS_CWD", ".").strip() or "."
    adapter = CypressEngineAdapter()
    ctx = EngineContext(
        run_id="sandbox_cypress",
        trace_id=new_trace_id(),
        project_name="qamesh-sandbox-smoke",
        environment="sandbox",
        artifacts_dir=tmp_path / "artifacts",
    )
    req = ExecutionRequest(
        run_id=ctx.run_id,
        trace_id=ctx.trace_id,
        suite_name="cypress_sandbox",
        options={
            "command": shlex.split(env["QAMESH_SANDBOX_CYPRESS_COMMAND"]),
            "report_globs": [env["QAMESH_SANDBOX_CYPRESS_JUNIT"]],
            "working_dir": cwd,
        },
    )
    adapter.setup(ctx)
    try:
        result = adapter.execute(req, ctx)
    finally:
        adapter.teardown(ctx)

    assert len(result.events) >= 1
    assert all(ev.engine_name == "cypress" and ev.layer == LayerType.WEB for ev in result.events)
    assert result.status in {RunStatus.PASSED, RunStatus.FAILED}


@pytest.mark.sandbox_smoke
def test_robotframework_real_suite_smoke(tmp_path: Path) -> None:
    env = _require_env(
        ["QAMESH_SANDBOX_ROBOT_COMMAND", "QAMESH_SANDBOX_ROBOT_XUNIT"],
        "Robot Framework",
    )
    cwd = os.environ.get("QAMESH_SANDBOX_ROBOT_CWD", ".").strip() or "."
    adapter = RobotFrameworkEngineAdapter()
    ctx = EngineContext(
        run_id="sandbox_robotframework",
        trace_id=new_trace_id(),
        project_name="qamesh-sandbox-smoke",
        environment="sandbox",
        artifacts_dir=tmp_path / "artifacts",
    )
    req = ExecutionRequest(
        run_id=ctx.run_id,
        trace_id=ctx.trace_id,
        suite_name="robotframework_sandbox",
        options={
            "command": shlex.split(env["QAMESH_SANDBOX_ROBOT_COMMAND"]),
            "report_globs": [env["QAMESH_SANDBOX_ROBOT_XUNIT"]],
            "working_dir": cwd,
        },
    )
    adapter.setup(ctx)
    try:
        result = adapter.execute(req, ctx)
    finally:
        adapter.teardown(ctx)

    assert len(result.events) >= 1
    assert all(
        ev.engine_name == "robotframework" and ev.layer == LayerType.CORE for ev in result.events
    )
    assert result.status in {RunStatus.PASSED, RunStatus.FAILED}


@pytest.mark.sandbox_smoke
def test_xray_cloud_sandbox_smoke() -> None:
    env = _require_env(
        [
            "QAMESH_SANDBOX_XRAY_CLIENT_ID",
            "QAMESH_SANDBOX_XRAY_CLIENT_SECRET",
            "QAMESH_SANDBOX_XRAY_PROJECT_KEY",
            "QAMESH_SANDBOX_XRAY_TEST_KEY",
        ],
        "Xray Cloud",
    )
    run, event = _sample_run_and_event(
        engine_name="selenium",
        layer=LayerType.WEB,
        metadata={"xray_test_key": env["QAMESH_SANDBOX_XRAY_TEST_KEY"]},
    )
    config: dict[str, Any] = {
        "client_id": env["QAMESH_SANDBOX_XRAY_CLIENT_ID"],
        "client_secret": env["QAMESH_SANDBOX_XRAY_CLIENT_SECRET"],
        "project_key": env["QAMESH_SANDBOX_XRAY_PROJECT_KEY"],
        "api_base_url": os.environ.get(
            "QAMESH_SANDBOX_XRAY_BASE_URL", "https://xray.cloud.getxray.app"
        ).strip(),
        "strict_mapping": True,
    }
    exec_key = os.environ.get("QAMESH_SANDBOX_XRAY_EXECUTION_KEY", "").strip()
    if exec_key:
        config["test_execution_key"] = exec_key

    notifier = XrayNotifier()
    notifier.validate_config(config)
    notifier.notify(NotificationPayload(run=run, events=(event,), config=config))


@pytest.mark.sandbox_smoke
def test_testrail_sandbox_smoke() -> None:
    env = _require_env(
        [
            "QAMESH_SANDBOX_TESTRAIL_URL",
            "QAMESH_SANDBOX_TESTRAIL_USERNAME",
            "QAMESH_SANDBOX_TESTRAIL_API_KEY",
            "QAMESH_SANDBOX_TESTRAIL_RUN_ID",
            "QAMESH_SANDBOX_TESTRAIL_CASE_ID",
        ],
        "TestRail",
    )
    run, event = _sample_run_and_event(
        engine_name="selenium",
        layer=LayerType.WEB,
        metadata={"testrail_case_id": int(env["QAMESH_SANDBOX_TESTRAIL_CASE_ID"])},
    )
    config: dict[str, Any] = {
        "base_url": env["QAMESH_SANDBOX_TESTRAIL_URL"],
        "username": env["QAMESH_SANDBOX_TESTRAIL_USERNAME"],
        "api_key": env["QAMESH_SANDBOX_TESTRAIL_API_KEY"],
        "run_id": int(env["QAMESH_SANDBOX_TESTRAIL_RUN_ID"]),
        "strict_mapping": True,
        "version": "sandbox-smoke",
    }

    notifier = TestRailNotifier()
    notifier.validate_config(config)
    notifier.notify(NotificationPayload(run=run, events=(event,), config=config))
