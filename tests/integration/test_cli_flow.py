"""End-to-end integration tests for the QAMesh CLI."""

from __future__ import annotations

import json
from pathlib import Path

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

    validate_res = runner.invoke(app, ["validate-config", "--config", str(cfg_path), "--json"])
    assert validate_res.exit_code == 0
    assert "top-secret-token" not in validate_res.stdout
    assert "***REDACTED***" in validate_res.stdout

    engines_res = runner.invoke(app, ["engines", "list", "--json"])
    assert engines_res.exit_code == 0
    assert any(item["name"] == "dummy" for item in json.loads(engines_res.stdout))

    run_pass = runner.invoke(app, ["run", "--engine", "dummy", "--config", str(cfg_path), "--json"])
    assert run_pass.exit_code == 0
    run_payload = json.loads(run_pass.stdout)
    run_id = run_payload["run"]["run_id"]
    assert run_payload["run"]["status"] == "passed"
    assert len(run_payload["events"]) == 1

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
    assert len(shown["events"]) == 1
