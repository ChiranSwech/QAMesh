"""End-to-end integration tests for the QAMesh CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app

runner = CliRunner()


@pytest.mark.integration
def test_cli_discovery_execution_and_retrieval(tmp_path: Path) -> None:
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: cli-e2e
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
engines:
  dummy:
    enabled: true
    options:
      scenario: pass
      api_token: top-secret-token
""",
        encoding="utf-8",
    )

    doctor_res = runner.invoke(app, ["doctor", "--config", str(cfg_path), "--json"])
    assert doctor_res.exit_code == 0
    doctor_data = json.loads(doctor_res.stdout)
    assert doctor_data["status"] == "ok"
    assert "dummy" in doctor_data["registered_engines"]
    assert "api" in doctor_data["registered_engines"]
    assert "playwright" in doctor_data["registered_engines"]
    assert "optional_dependencies" in doctor_data
    assert "mcp" in doctor_data["optional_dependencies"]

    plugin_doctor_res = runner.invoke(
        app,
        ["doctor", "--config", str(cfg_path), "--plugins", "--json"],
    )
    assert plugin_doctor_res.exit_code == 0
    plugin_doctor_data = json.loads(plugin_doctor_res.stdout)
    readiness = plugin_doctor_data["plugin_readiness"]
    dummy_status = next(item for item in readiness["engines"] if item["name"] == "dummy")
    assert plugin_doctor_data["status"] == "ok"
    assert readiness["network_checks"] == "not_run"
    assert dummy_status["configuration"] == "valid"
    assert dummy_status["status"] == "ready"
    assert "top-secret-token" not in plugin_doctor_res.stdout

    validate_res = runner.invoke(app, ["validate-config", "--config", str(cfg_path), "--json"])
    assert validate_res.exit_code == 0
    assert "top-secret-token" not in validate_res.stdout
    assert "***REDACTED***" in validate_res.stdout

    engines_res = runner.invoke(app, ["engines", "list", "--json"])
    assert engines_res.exit_code == 0
    discovered_names = {item["name"] for item in json.loads(engines_res.stdout)}
    assert {"dummy", "api", "playwright"}.issubset(discovered_names)

    custom_trace_id = "11111111222222223333333344444444"
    run_report_path = tmp_path / "run-report.md"
    run_pass = runner.invoke(
        app,
        [
            "run",
            "--engine",
            "dummy",
            "--option",
            "dummy.count=2",
            "--trace-id",
            custom_trace_id,
            "--report-format",
            "markdown",
            "--report-out",
            str(run_report_path),
            "--config",
            str(cfg_path),
            "--json",
        ],
    )
    assert run_pass.exit_code == 0
    run_payload = json.loads(run_pass.stdout)
    run_id = run_payload["run"]["run_id"]
    assert run_payload["run"]["status"] == "passed"
    assert run_payload["run"]["trace_id"] == custom_trace_id
    assert len(run_payload["events"]) == 2
    assert run_report_path.is_file()
    assert custom_trace_id in run_report_path.read_text(encoding="utf-8")

    run_mixed = runner.invoke(
        app,
        ["run", "--engine", "dummy", "--scenario", "mixed", "--config", str(cfg_path), "--json"],
    )
    assert run_mixed.exit_code == 1
    mixed_payload = json.loads(run_mixed.stdout)
    assert mixed_payload["run"]["status"] == "failed"
    assert mixed_payload["run"]["total_events"] == 3

    list_res = runner.invoke(app, ["runs", "list", "--config", str(cfg_path), "--json"])
    assert list_res.exit_code == 0
    listed = json.loads(list_res.stdout)
    assert len(listed) == 2

    show_res = runner.invoke(app, ["runs", "show", run_id, "--config", str(cfg_path), "--json"])
    assert show_res.exit_code == 0
    shown = json.loads(show_res.stdout)
    assert shown["run"]["run_id"] == run_id
    assert len(shown["events"]) == 2

    report_res = runner.invoke(
        app,
        ["runs", "report", run_id, "--config", str(cfg_path), "--json"],
    )
    assert report_res.exit_code == 0
    assert json.loads(report_res.stdout)["run"]["run_id"] == run_id

    junit_path = tmp_path / "run.xml"
    junit_res = runner.invoke(
        app,
        [
            "runs",
            "report",
            run_id,
            "--format",
            "junit",
            "--output",
            str(junit_path),
            "--config",
            str(cfg_path),
        ],
    )
    assert junit_res.exit_code == 0
    assert junit_path.read_text(encoding="utf-8").startswith('<?xml version="1.0"')

    sarif_path = tmp_path / "run.sarif"
    sarif_res = runner.invoke(
        app,
        [
            "runs",
            "report",
            run_id,
            "--format",
            "sarif",
            "--output",
            str(sarif_path),
            "--config",
            str(cfg_path),
        ],
    )
    assert sarif_res.exit_code == 0
    assert json.loads(sarif_path.read_text(encoding="utf-8"))["version"] == "2.1.0"

    trace_res = runner.invoke(
        app,
        ["runs", "trace", custom_trace_id, "--config", str(cfg_path), "--json"],
    )
    assert trace_res.exit_code == 0
    trace_payload = json.loads(trace_res.stdout)
    assert trace_payload["trace_id"] == custom_trace_id
    assert trace_payload["total_events"] == 2


@pytest.mark.integration
def test_plugin_doctor_reports_invalid_config_without_echoing_values(tmp_path: Path) -> None:
    cfg_path = tmp_path / "qamesh-invalid-plugin.yaml"
    cfg_path.write_text(
        """
version: "1"
engines:
  dummy:
    enabled: true
    options:
      scenario: secret-invalid-scenario
notifiers:
  slack:
    enabled: true
    options:
      webhook_url: private-webhook-value
      unexpected: private-option-value
  missing_plugin:
    enabled: true
    options:
      secret_token: never-print-this
""",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["doctor", "--config", str(cfg_path), "--plugins", "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    readiness = payload["plugin_readiness"]
    assert payload["status"] == "needs_attention"
    assert readiness["summary"]["needs_attention"] == 3
    invalid_dummy = next(item for item in readiness["engines"] if item["name"] == "dummy")
    invalid_slack = next(item for item in readiness["notifiers"] if item["name"] == "slack")
    missing_plugin = next(
        item for item in readiness["notifiers"] if item["name"] == "missing_plugin"
    )
    assert invalid_dummy["status"] == "needs_attention"
    assert invalid_slack["status"] == "needs_attention"
    assert missing_plugin["registered"] is False
    for secret in (
        "secret-invalid-scenario",
        "private-webhook-value",
        "private-option-value",
        "never-print-this",
    ):
        assert secret not in result.stdout


@pytest.mark.integration
def test_plugin_doctor_reports_missing_local_runner(tmp_path: Path) -> None:
    cfg_path = tmp_path / "qamesh-k6.yaml"
    cfg_path.write_text(
        """
version: "1"
engines:
  k6:
    enabled: true
    options:
      k6_command: [qamesh-missing-k6-for-test]
""",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["doctor", "--config", str(cfg_path), "--plugins", "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    k6_status = next(
        item for item in payload["plugin_readiness"]["engines"] if item["name"] == "k6"
    )
    assert payload["status"] == "needs_attention"
    assert k6_status["status"] == "needs_attention"
    assert k6_status["prerequisites"] == [
        {
            "name": "qamesh-missing-k6-for-test",
            "available": False,
            "required": True,
            "purpose": "performance runner",
        }
    ]


@pytest.mark.integration
def test_plugin_doctor_checks_environment_backed_github_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "qamesh-github-checks.yaml"
    cfg_path.write_text(
        """
version: "1"
notifiers:
  github_checks:
    enabled: true
    options:
      token_env: QAMESH_TEST_GITHUB_TOKEN
      repository_env: QAMESH_TEST_GITHUB_REPOSITORY
      head_sha_env: QAMESH_TEST_GITHUB_SHA
""",
        encoding="utf-8",
    )
    for env_name in (
        "QAMESH_TEST_GITHUB_TOKEN",
        "QAMESH_TEST_GITHUB_REPOSITORY",
        "QAMESH_TEST_GITHUB_SHA",
    ):
        monkeypatch.delenv(env_name, raising=False)

    result = runner.invoke(app, ["doctor", "--config", str(cfg_path), "--plugins", "--json"])

    assert result.exit_code == 2
    readiness = json.loads(result.stdout)["plugin_readiness"]
    github_checks = next(item for item in readiness["notifiers"] if item["name"] == "github_checks")
    assert readiness["network_checks"] == "not_run"
    assert github_checks["status"] == "needs_attention"
    assert [item["available"] for item in github_checks["prerequisites"]] == [False, False, False]


@pytest.mark.integration
def test_plugin_doctor_checks_playwright_browser_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "qamesh-playwright.yaml"
    cfg_path.write_text(
        """
version: "1"
engines:
  playwright:
    enabled: true
    options:
      mode: native
      base_url: https://example.invalid
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty-browser-cache"))

    result = runner.invoke(app, ["doctor", "--config", str(cfg_path), "--plugins", "--json"])

    assert result.exit_code == 2
    readiness = json.loads(result.stdout)["plugin_readiness"]
    playwright = next(item for item in readiness["engines"] if item["name"] == "playwright")
    browser = next(
        item for item in playwright["prerequisites"] if item["name"] == "chromium browser binary"
    )
    assert playwright["status"] == "needs_attention"
    assert browser["available"] is False


@pytest.mark.integration
def test_doctor_connectivity_is_opt_in_and_reports_unsupported_without_sending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "qamesh-connectivity.yaml"
    cfg_path.write_text(
        f"""
version: "1"
storage:
  sqlite_path: "{(tmp_path / "qamesh.db").as_posix()}"
notifiers:
  github:
    enabled: true
    options:
      repository: community/qamesh
      pr_number: 42
      token: github-secret
  slack:
    enabled: true
    options:
      webhook_url: https://hooks.slack.example/secret-token
""",
        encoding="utf-8",
    )
    requests: list[str] = []

    def fake_request(
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        timeout_seconds: float,
    ) -> tuple[int, list[Any]]:
        requests.append(method)
        return 200, []

    monkeypatch.setattr("qamesh.notifiers.connectivity.request_json", fake_request)

    result = runner.invoke(app, ["doctor", "--config", str(cfg_path), "--connectivity", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    readiness = payload["plugin_readiness"]
    assert readiness["network_checks"] == "completed"
    assert readiness["connectivity_summary"] == {
        "passed": 1,
        "failed": 0,
        "unsupported": 1,
        "not_run": 0,
    }
    github = next(item for item in readiness["notifiers"] if item["name"] == "github")
    slack = next(item for item in readiness["notifiers"] if item["name"] == "slack")
    assert github["connectivity"]["status"] == "passed"
    assert slack["connectivity"]["status"] == "unsupported"
    assert requests == ["GET"]
    assert "github-secret" not in result.stdout
    assert "secret-token" not in result.stdout


@pytest.mark.integration
def test_doctor_connectivity_failure_sets_needs_attention_without_echoing_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "qamesh-connectivity-failure.yaml"
    cfg_path.write_text(
        """
version: "1"
notifiers:
  github:
    enabled: true
    options:
      repository: community/qamesh
      pr_number: 42
      token: github-secret
""",
        encoding="utf-8",
    )

    def fail_request(*args: Any, **kwargs: Any) -> tuple[int, list[Any]]:
        raise RuntimeError("private server response with github-secret")

    monkeypatch.setattr("qamesh.notifiers.connectivity.request_json", fail_request)

    result = runner.invoke(app, ["doctor", "--config", str(cfg_path), "--connectivity", "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["status"] == "needs_attention"
    assert payload["plugin_readiness"]["connectivity_summary"]["failed"] == 1
    github = next(
        item for item in payload["plugin_readiness"]["notifiers"] if item["name"] == "github"
    )
    assert github["connectivity"]["detail"] == "request_failed"
    assert "github-secret" not in result.stdout
    assert "private server response" not in result.stdout
