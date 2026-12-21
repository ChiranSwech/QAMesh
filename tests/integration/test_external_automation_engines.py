"""Contract checks for JUnit-based external automation suite integrations."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from qamesh.core.contracts import EngineContext, ExecutionRequest
from qamesh.core.events import EventStatus, LayerType, RunStatus, new_trace_id
from qamesh.core.plugins import PluginRegistry
from qamesh.engines.appium import AppiumEngineAdapter
from qamesh.engines.appium.adapter import AppiumEnginePlugin
from qamesh.engines.cypress import CypressEngineAdapter
from qamesh.engines.cypress.adapter import CypressEnginePlugin
from qamesh.engines.robotframework import RobotFrameworkEngineAdapter
from qamesh.engines.robotframework.adapter import RobotFrameworkEnginePlugin
from qamesh.engines.selenium import SeleniumEngineAdapter
from qamesh.engines.selenium.adapter import SeleniumEnginePlugin


def _suite_script(tmp_path: Path) -> Path:
    script = tmp_path / "write_junit.py"
    script.write_text(
        """
from pathlib import Path
Path('reports').mkdir(exist_ok=True)
Path('reports/TEST-suite.xml').write_text('''<testsuite name="demo" tests="1">
  <testcase classname="checkout" name="test_payment" time="0.25">
    <properties>
      <property name="qamesh.test_id" value="QA-102" />
      <property name="xray_test_key" value="STORE-102" />
    </properties>
  </testcase>
</testsuite>''', encoding='utf-8')
""",
        encoding="utf-8",
    )
    return script


def _request(tmp_path: Path, trace_id: str) -> ExecutionRequest:
    return ExecutionRequest(
        run_id="suite-run-1",
        trace_id=trace_id,
        suite_name="community-suite",
        environment="ci",
        timeout_seconds=10,
        options={
            "command": [sys.executable, str(_suite_script(tmp_path))],
            "report_globs": ["reports/TEST-*.xml"],
            "working_dir": str(tmp_path),
            "device_info": {"browser": "chrome", "platform": "android"},
        },
    )


@pytest.mark.parametrize(
    ("adapter", "expected_engine", "expected_layer"),
    [
        (SeleniumEngineAdapter(), "selenium", LayerType.WEB),
        (AppiumEngineAdapter(), "appium", LayerType.MOBILE),
        (CypressEngineAdapter(), "cypress", LayerType.WEB),
        (RobotFrameworkEngineAdapter(), "robotframework", LayerType.CORE),
    ],
)
def test_external_suite_normalizes_junit_and_preserves_management_metadata(
    adapter: SeleniumEngineAdapter | AppiumEngineAdapter,
    expected_engine: str,
    expected_layer: LayerType,
    tmp_path: Path,
) -> None:
    trace_id = new_trace_id()
    context = EngineContext(
        run_id="suite-run-1",
        trace_id=trace_id,
        project_name="qa-mesh-tests",
        environment="ci",
        artifacts_dir=tmp_path / "artifacts",
    )
    adapter.validate_config(
        {
            "command": [sys.executable, str(_suite_script(tmp_path))],
            "report_globs": ["reports/TEST-*.xml"],
            "working_dir": str(tmp_path),
            "device_info": {"browser": "chrome", "platform": "android"},
        }
    )

    result = adapter.execute(_request(tmp_path, trace_id), context)

    assert result.status == RunStatus.PASSED
    assert result.exit_code == 0
    assert len(result.events) == 1
    event = result.events[0]
    assert event.engine_name == expected_engine
    assert event.layer == expected_layer
    assert event.status == EventStatus.PASSED
    assert event.trace_id == trace_id
    assert event.device_info == {"browser": "chrome", "platform": "android"}
    assert event.metadata["test_id"] == "QA-102"
    assert event.metadata["xray_test_key"] == "STORE-102"


def test_external_suite_uses_argv_and_rejects_unsafe_report_paths(tmp_path: Path) -> None:
    adapter = SeleniumEngineAdapter()
    with pytest.raises(ValueError, match="relative to working_dir"):
        adapter.validate_config(
            {
                "command": [sys.executable, "-c", "pass"],
                "report_globs": [str(tmp_path / "outside.xml")],
            }
        )


def test_external_suite_without_junit_report_is_an_error(tmp_path: Path) -> None:
    adapter = AppiumEngineAdapter()
    request = ExecutionRequest(
        run_id="suite-run-missing",
        trace_id=new_trace_id(),
        suite_name="appium-suite",
        options={
            "command": [sys.executable, "-c", "print('runner completed')"],
            "report_globs": ["reports/TEST-*.xml"],
            "working_dir": str(tmp_path),
        },
    )
    context = EngineContext(
        run_id=request.run_id,
        trace_id=request.trace_id,
        project_name="qa-mesh-tests",
        environment="local",
        artifacts_dir=tmp_path / "artifacts",
    )

    result = adapter.execute(request, context)

    assert result.status == RunStatus.ERROR
    assert result.events[0].status == EventStatus.ERROR
    assert result.events[0].error is not None
    assert result.events[0].error.error_type == "JUnitReportMissing"


def test_external_suite_does_not_import_stale_junit_report(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    stale = reports / "TEST-old.xml"
    stale.write_text(
        '<testsuite><testcase classname="old" name="stale" /></testsuite>',
        encoding="utf-8",
    )
    request = ExecutionRequest(
        run_id="suite-run-stale",
        trace_id=new_trace_id(),
        suite_name="cypress-suite",
        options={
            "command": [sys.executable, "-c", "pass"],
            "report_globs": ["reports/TEST-*.xml"],
            "working_dir": str(tmp_path),
        },
    )
    context = EngineContext(
        run_id=request.run_id,
        trace_id=request.trace_id,
        project_name="qa-mesh-tests",
        environment="local",
        artifacts_dir=tmp_path / "artifacts",
    )

    result = CypressEngineAdapter().execute(request, context)

    assert result.status == RunStatus.ERROR
    assert len(result.events) == 1
    assert result.events[0].error is not None
    assert result.events[0].error.error_type == "JUnitReportMissing"


def test_external_suite_imports_a_report_updated_in_place(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "TEST-suite.xml").write_text(
        '<testsuite><testcase classname="old" name="stale" /></testsuite>',
        encoding="utf-8",
    )
    trace_id = new_trace_id()
    context = EngineContext(
        run_id="suite-run-updated",
        trace_id=trace_id,
        project_name="qa-mesh-tests",
        environment="ci",
        artifacts_dir=tmp_path / "artifacts",
    )
    request = ExecutionRequest(
        run_id=context.run_id,
        trace_id=trace_id,
        suite_name="cypress-suite",
        options={
            "command": [sys.executable, str(_suite_script(tmp_path))],
            "report_globs": ["reports/TEST-*.xml"],
            "working_dir": str(tmp_path),
        },
    )

    result = CypressEngineAdapter().execute(request, context)

    assert result.status == RunStatus.PASSED
    assert len(result.events) == 1
    assert result.events[0].test_case == "checkout::test_payment"


def test_external_suite_plugins_register_through_the_public_contract() -> None:
    registry = PluginRegistry()
    registry.register_plugin(SeleniumEnginePlugin(), name="selenium")
    registry.register_plugin(AppiumEnginePlugin(), name="appium")
    registry.register_plugin(CypressEnginePlugin(), name="cypress")
    registry.register_plugin(RobotFrameworkEnginePlugin(), name="robotframework")

    assert {item.name for item in registry.list_engines()} == {
        "appium",
        "cypress",
        "robotframework",
        "selenium",
    }
