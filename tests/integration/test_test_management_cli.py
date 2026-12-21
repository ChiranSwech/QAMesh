"""CLI workflows for zero-network mapping checks and explicit TestRail run creation."""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunRecord,
    RunStatus,
    new_trace_id,
)
from qamesh.core.storage import SQLiteStore

runner = CliRunner()
cli_module = importlib.import_module("qamesh.cli.app")


def _seed_cli_run(tmp_path: Path, *, mapped: bool = True) -> tuple[Path, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "qamesh.db"
    config_path = tmp_path / "qamesh.yaml"
    case_map = "{ qa-payment: 104 }" if mapped else "{}"
    config_path.write_text(
        f"""
version: "1"
project_name: storefront
storage:
  sqlite_path: "{db_path.as_posix()}"
notifiers:
  testrail:
    enabled: false
    options:
      base_url: https://testrail.example
      username: qa@example.com
      api_key: fake-secret
      case_id_map: {case_map}
""",
        encoding="utf-8",
    )

    run_id = "qamesh-cli-run"
    trace_id = new_trace_id()
    started = datetime.now(UTC)
    run = RunRecord(
        run_id=run_id,
        project_name="storefront",
        environment="ci",
        engines=["cypress"],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        started_at=started,
        ended_at=started + timedelta(seconds=1),
        duration_ms=1000,
        total_events=1,
        passed_events=1,
    )
    event = EventSchemaV1(
        run_id=run_id,
        trace_id=trace_id,
        engine_name="cypress",
        layer=LayerType.WEB,
        suite_name="checkout",
        test_case="checkout::payment",
        status=EventStatus.PASSED,
        started_at=started,
        ended_at=started + timedelta(seconds=1),
        duration_ms=1000,
        environment="ci",
        metadata={"test_id": "qa-payment"},
    )
    store = SQLiteStore(db_path)
    store.initialize()
    store.create_run(run)
    store.save_events([event])
    store.close()
    return config_path, run_id


def test_notifier_check_mappings_cli_reports_ready_and_unmapped_cases(tmp_path: Path) -> None:
    config_path, run_id = _seed_cli_run(tmp_path)

    ready = runner.invoke(
        app,
        [
            "notifiers",
            "check-mappings",
            run_id,
            "--notifier",
            "testrail",
            "--config",
            str(config_path),
            "--json",
        ],
    )
    assert ready.exit_code == 0
    ready_report = json.loads(ready.stdout)
    assert ready_report["ready"] is True
    assert ready_report["mapped_events"] == 1

    config_path, run_id = _seed_cli_run(tmp_path / "unmapped", mapped=False)
    not_ready = runner.invoke(
        app,
        [
            "notifiers",
            "check-mappings",
            run_id,
            "--notifier",
            "testrail",
            "--config",
            str(config_path),
            "--json",
        ],
    )
    assert not_ready.exit_code == 1
    not_ready_report = json.loads(not_ready.stdout)
    assert not_ready_report["ready"] is False
    assert not_ready_report["unmapped_tests"] == ["checkout::payment"]


def test_testrail_create_run_cli_uses_only_validated_mapped_cases(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    config_path, run_id = _seed_cli_run(tmp_path)
    calls: list[tuple[Any, dict[str, Any]]] = []

    def fake_create(credentials: Any, **kwargs: Any) -> int:
        calls.append((credentials, kwargs))
        return 990

    monkeypatch.setattr(cli_module, "create_testrail_run", fake_create)
    result = runner.invoke(
        app,
        [
            "notifiers",
            "testrail",
            "create-run",
            "--qamesh-run-id",
            run_id,
            "--project-id",
            "3",
            "--suite-id",
            "7",
            "--config",
            str(config_path),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["created"] is True
    assert report["testrail_run_id"] == 990
    assert report["case_ids"] == [104]
    assert len(calls) == 1
    assert calls[0][1]["case_ids"] == [104]


def test_testrail_create_run_cli_stops_before_remote_write_when_mappings_fail(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    config_path, run_id = _seed_cli_run(tmp_path, mapped=False)

    def fail_create(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("TestRail must not be changed when mapping checks fail")

    monkeypatch.setattr(cli_module, "create_testrail_run", fail_create)
    result = runner.invoke(
        app,
        [
            "notifiers",
            "testrail",
            "create-run",
            "--qamesh-run-id",
            run_id,
            "--project-id",
            "3",
            "--suite-id",
            "7",
            "--config",
            str(config_path),
            "--json",
        ],
    )

    assert result.exit_code == 1
    report = json.loads(result.stdout)
    assert report["created"] is False
    assert report["unmapped_tests"] == ["checkout::payment"]
