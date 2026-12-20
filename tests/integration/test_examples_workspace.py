"""End-to-end integration tests validating the examples/storefront-qa showcase workspace."""

from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import load_config

cli_runner = CliRunner()
_EXAMPLE_DIR = Path(__file__).resolve().parents[2] / "examples" / "storefront-qa"


def _load_showcase_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "storefront_run_demo", _EXAMPLE_DIR / "run_demo.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.integration
def test_storefront_example_config_and_end_to_end_showcase(tmp_path: Path) -> None:
    cfg_path = _EXAMPLE_DIR / "qamesh.yaml"
    cfg = load_config(config_path=cfg_path)
    assert cfg.project_name == "storefront-qa-demo"
    assert {"api", "playwright", "accessibility", "k6", "evals", "explore"}.issubset(cfg.engines)

    validate_res = cli_runner.invoke(app, ["validate-config", "--config", str(cfg_path), "--json"])
    assert validate_res.exit_code == 0, validate_res.output

    showcase = _load_showcase_module()
    summary = showcase.execute_showcase(
        work_dir=tmp_path,
        with_k6=None,
        include_pytest_suites=True,
        export_report=True,
    )

    assert summary["k6_executed"] is (shutil.which("k6") is not None)
    assert summary["primary_run"]["status"] == "passed"
    assert summary["primary_run"]["failed_events"] == 0
    assert summary["primary_run"]["trace_headers_observed_by_server"] >= 5
    assert [r["status"] for r in summary["pytest_runs"]] == ["passed", "passed"]
    assert summary["discovery"]["discovered_routes"] >= 10
    assert summary["analytics"]["runs_analyzed"] == 3

    export_info = summary["export"]
    assert export_info is not None
    assert export_info["runs_exported"] == 3
    out_dir = Path(export_info["output_dir"])
    assert (out_dir / "index.html").is_file()
    assert (out_dir / "report.html").is_file()
    assert Path(export_info["standalone_report_file"]).is_file()
    manifest = json.loads((out_dir / "data" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["static_mode"] is True
    assert len(manifest["runs"]) == 3
