"""End-to-end showcase runner for the QAMesh Storefront demo workspace."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

_EXAMPLE_DIR = Path(__file__).resolve().parent
if str(_EXAMPLE_DIR) not in sys.path:
    sys.path.insert(0, str(_EXAMPLE_DIR))

from app import start_storefront_server  # noqa: E402

from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig, load_config  # noqa: E402
from qamesh.core.discovery import discover_routes, identify_test_gaps  # noqa: E402
from qamesh.core.execution import ExecutionRunner  # noqa: E402
from qamesh.core.plugins import build_default_registry  # noqa: E402
from qamesh.core.reporting import analyze_flakiness, select_risk_based_tests  # noqa: E402
from qamesh.core.storage import SQLiteStore  # noqa: E402
from qamesh.dashboard import export_static_bundle  # noqa: E402


def execute_showcase(
    *,
    work_dir: Path | None = None,
    with_k6: bool | None = None,
    include_pytest_suites: bool = True,
    export_report: bool = False,
    report_out_dir: Path | None = None,
) -> dict[str, Any]:
    """Spin up the storefront app and run multi-layer QAMesh suites end-to-end."""
    root = (work_dir or _EXAMPLE_DIR).resolve()
    base_cfg = load_config(config_path=_EXAMPLE_DIR / "qamesh.yaml")

    cfg = QAMeshConfig(
        project_name=base_cfg.project_name,
        environment=base_cfg.environment,
        storage=StorageConfig(sqlite_path=root / ".qamesh" / "storefront-showcase.db"),
        execution=ExecutionConfig(artifacts_dir=root / ".qamesh" / "artifacts"),
        mcp=base_cfg.mcp,
        engines=base_cfg.engines,
    )

    k6_bin = shutil.which("k6")
    if with_k6 is True and k6_bin is None:
        raise RuntimeError("--with-k6 requested, but 'k6' binary was not found on PATH.")
    run_k6 = k6_bin is not None if with_k6 is None else with_k6

    server = start_storefront_server(host="127.0.0.1", port=0)
    registry = build_default_registry(load_entrypoints=True)
    store = SQLiteStore(cfg.storage.sqlite_path)
    store.initialize()
    try:
        runner = ExecutionRunner(config=cfg, registry=registry, store=store)

        engines = ["api", "playwright", "accessibility", "evals", "explore"]
        overrides: dict[str, dict[str, Any]] = {
            "api": {"base_url": server.base_url},
            "playwright": {"base_url": server.base_url},
            "accessibility": {"base_url": server.base_url},
            "explore": {"base_url": server.base_url},
        }
        if run_k6:
            engines.append("k6")
            overrides["k6"] = {
                "base_url": server.base_url,
                "profiles": [
                    {
                        "name": "catalog_smoke_load",
                        "script_path": str((_EXAMPLE_DIR / "k6" / "smoke.js").resolve()),
                        "vus": 2,
                        "duration": "1s",
                        "thresholds": [
                            {"metric": "http_req_duration_p95", "op": "lte", "target": 500.0},
                            {"metric": "http_req_failed_rate", "op": "lte", "target": 0.05},
                        ],
                    }
                ],
            }

        primary_run, primary_events = runner.run(
            engines=engines,
            suite_name="storefront-full-stack",
            engine_options_override=overrides,
        )

        pytest_runs: list[dict[str, Any]] = []
        if include_pytest_suites:
            api_py_run, api_py_events = runner.run(
                engines=["api"],
                suite_name="storefront-pytest-api",
                engine_options_override={
                    "api": {
                        "mode": "pytest",
                        "base_url": server.base_url,
                        "pytest_paths": [str((_EXAMPLE_DIR / "tests_api").resolve())],
                    }
                },
            )
            web_py_run, web_py_events = runner.run(
                engines=["playwright"],
                suite_name="storefront-pytest-web",
                engine_options_override={
                    "playwright": {
                        "mode": "pytest",
                        "base_url": server.base_url,
                        "pytest_paths": [str((_EXAMPLE_DIR / "tests_web").resolve())],
                    }
                },
            )
            pytest_runs = [
                {
                    "suite": "pytest-api",
                    "run_id": api_py_run.run_id,
                    "status": api_py_run.status.value,
                    "events": len(api_py_events),
                },
                {
                    "suite": "pytest-web",
                    "run_id": web_py_run.run_id,
                    "status": web_py_run.status.value,
                    "events": len(web_py_events),
                },
            ]

        trace_headers_observed = sum(
            1
            for req in server.state.requests
            if primary_run.trace_id in (req.get("traceparent") or "")
        )
        routes = discover_routes(config=cfg, root_dir=_EXAMPLE_DIR)
        gaps = identify_test_gaps(config=cfg, store=store, root_dir=_EXAMPLE_DIR)
        flakiness = analyze_flakiness(store=store, limit=20)
        risk = select_risk_based_tests(
            config=cfg,
            registry=registry,
            store=store,
            root_dir=_EXAMPLE_DIR,
            changed_files=[
                "examples/storefront-qa/app.py",
                "examples/storefront-qa/tests_web/test_storefront_web.py",
            ],
        )

        exported_summary: dict[str, Any] | None = None
        if export_report:
            target_out = (report_out_dir or (root / ".qamesh" / "report-bundle")).resolve()
            exported_summary = export_static_bundle(
                cfg,
                store=store,
                registry=registry,
                output_dir=target_out,
                limit=20,
                root_dir=root,
            )

        return {
            "base_url": server.base_url,
            "k6_executed": run_k6,
            "primary_run": {
                "run_id": primary_run.run_id,
                "status": primary_run.status.value,
                "trace_id": primary_run.trace_id,
                "engines": primary_run.engines,
                "total_events": len(primary_events),
                "passed_events": primary_run.passed_events,
                "failed_events": primary_run.failed_events,
                "trace_headers_observed_by_server": trace_headers_observed,
            },
            "pytest_runs": pytest_runs,
            "discovery": {
                "discovered_routes": len(routes.routes),
                "covered_count": gaps["covered_count"],
                "gap_count": gaps["gap_count"],
            },
            "analytics": {
                "runs_analyzed": flakiness.runs_analyzed,
                "flaky_tests": flakiness.flaky_tests,
                "risk_selected_count": risk.selected_count,
            },
            "export": exported_summary,
        }
    finally:
        store.close()
        server.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the QAMesh Storefront end-to-end showcase.")
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=_EXAMPLE_DIR,
        help="Workspace directory for SQLite DB and artifacts (default: example directory).",
    )
    parser.add_argument(
        "--with-k6",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Force enabling/disabling live Grafana k6 load profile execution.",
    )
    parser.add_argument(
        "--no-pytest-suites",
        action="store_true",
        help="Skip secondary pytest API/Web bridge runs.",
    )
    parser.add_argument(
        "--export-report",
        action="store_true",
        help="Export a static HTML/JSON dashboard bundle after execution.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Optional static bundle output directory.",
    )
    args = parser.parse_args()

    summary = execute_showcase(
        work_dir=args.work_dir,
        with_k6=args.with_k6,
        include_pytest_suites=not args.no_pytest_suites,
        export_report=args.export_report,
        report_out_dir=args.out_dir,
    )
    print(json.dumps(summary, indent=2, default=str))
    primary_status = summary["primary_run"]["status"]
    if primary_status != "passed" or any(r["status"] != "passed" for r in summary["pytest_runs"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
