"""End-to-end Phase 5 and Phase 6 integration tests (k6, AI Evals, Explore, Visual, MCP)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.config import ExecutionConfig, PermissionProfile, QAMeshConfig, StorageConfig
from qamesh.core.events import EventStatus, EvidenceKind, LayerType, RunStatus
from qamesh.core.execution import ExecutionRunner
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.explore import ExplorationTrace
from qamesh.mcp.server import create_mcp_server


def _extract_structured(result: Any) -> dict[str, Any]:
    if getattr(result, "structured_content", None) is not None:
        return dict(result.structured_content)
    if getattr(result, "structuredContent", None) is not None:
        return dict(result.structuredContent)
    return dict(json.loads(result.content[0].text))


@pytest.mark.integration
def test_k6_performance_sla_pass_and_fail_e2e(
    tmp_path: Path,
    local_test_server: Any,
    phase6_registry: PluginRegistry,
) -> None:
    stub = tmp_path / "stub_k6_e2e.py"
    stub.write_text(
        """
import json, os, pathlib
summary = {
  "metrics": {
    "http_req_duration": {"values": {"avg": 30.0, "p(95)": 165.0, "p(99)": 240.0}},
    "http_req_failed": {"values": {"rate": 0.0}},
    "checks": {"values": {"rate": 1.0}}
  }
}
out_sum = pathlib.Path(os.environ["QAMESH_K6_SUMMARY_EXPORT"])
out_sum.write_text(json.dumps(summary), encoding="utf-8")
ts_points = [
  json.dumps({"type": "Point", "metric": "http_req_duration", "data": {"value": 150.0}}),
  json.dumps({"type": "Point", "metric": "http_req_duration", "data": {"value": 180.0}}),
]
out_ts = pathlib.Path(os.environ["QAMESH_K6_TIMESERIES_JSON"])
out_ts.write_text("\\n".join(ts_points), encoding="utf-8")
print("traceparent=" + os.environ.get("TRACEPARENT", ""))
""",
        encoding="utf-8",
    )

    cfg = QAMeshConfig(
        project_name="k6-e2e",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=phase6_registry, store=store)
    try:
        pass_run, pass_events = runner.run(
            engines=["k6"],
            engine_options_override={
                "k6": {
                    "k6_command": [sys.executable, str(stub)],
                    "base_url": local_test_server.base_url,
                    "profiles": [
                        {
                            "name": "smoke_sla_ok",
                            "target_url": "/api/health",
                            "thresholds": [
                                {"metric": "http_req_duration_p95", "op": "lte", "target": 200.0}
                            ],
                        }
                    ],
                }
            },
        )
        assert pass_run.status == RunStatus.PASSED
        assert pass_events[0].layer == LayerType.PERFORMANCE
        assert pass_events[0].metrics["timeseries_points"] == 2.0

        fail_run, fail_events = runner.run(
            engines=["k6"],
            engine_options_override={
                "k6": {
                    "k6_command": [sys.executable, str(stub)],
                    "base_url": local_test_server.base_url,
                    "profiles": [
                        {
                            "name": "strict_sla_fail",
                            "target_url": "/api/health",
                            "thresholds": [
                                {"metric": "http_req_duration_p95", "op": "lte", "target": 100.0}
                            ],
                        }
                    ],
                }
            },
        )
        assert fail_run.status == RunStatus.FAILED
        assert fail_events[0].error is not None
        assert fail_events[0].error.error_type == "PerformanceSLAViolationError"
    finally:
        store.close()


@pytest.mark.integration
def test_unified_evals_deepeval_ragas_promptfoo_and_redaction(
    tmp_path: Path,
    phase6_registry: PluginRegistry,
) -> None:
    deepeval_json = tmp_path / "deepeval.json"
    deepeval_json.write_text(
        json.dumps(
            {
                "testCases": [
                    {
                        "name": "faithfulness_pass",
                        "success": True,
                        "metricsData": [
                            {
                                "name": "Faithfulness",
                                "score": 0.91,
                                "threshold": 0.7,
                                "success": True,
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    ragas_json = tmp_path / "ragas.json"
    ragas_json.write_text(
        json.dumps(
            {"scores": [{"name": "rag_eval_ok", "faithfulness": 0.88, "context_recall": 0.92}]}
        ),
        encoding="utf-8",
    )

    promptfoo_stub = tmp_path / "promptfoo_stub.py"
    promptfoo_stub.write_text(
        """
import json, os, pathlib
out = pathlib.Path(os.environ["PROMPTFOO_OUTPUT_PATH"])
payload = {
  "results": {
    "results": [
      {
        "testCase": {"description": "promptfoo_secret_fail"},
        "latencyMs": 95,
        "provider": {"id": "mock-llm"},
        "response": {"output": "Authorization Bearer leaked-eval-secret"},
        "gradingResult": {
          "pass": False,
          "score": 0.35,
          "componentResults": [
            {"pass": False, "score": 0.35, "assertion": {"type": "contains"}}
          ]
        }
      }
    ]
  }
}
out.write_text(json.dumps(payload), encoding="utf-8")
""",
        encoding="utf-8",
    )

    cfg = QAMeshConfig(
        project_name="evals-e2e",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=phase6_registry, store=store)
    try:
        run_record, events = runner.run(
            engines=["evals"],
            engine_options_override={
                "evals": {
                    "deepeval_report_path": str(deepeval_json),
                    "ragas_report_path": str(ragas_json),
                    "promptfoo_command": [sys.executable, str(promptfoo_stub)],
                    "cases": [
                        {
                            "name": "deterministic_ok",
                            "prompt": "Greet user",
                            "actual_output": "Hello QA team",
                            "expected_output": "Hello QA team",
                        }
                    ],
                }
            },
        )
        assert run_record.status == RunStatus.FAILED
        assert len(events) == 4
        assert run_record.passed_events == 3
        assert run_record.failed_events == 1

        by_name = {ev.test_case: ev for ev in events}
        assert by_name["promptfoo_secret_fail"].status == EventStatus.FAILED
        assert by_name["promptfoo_secret_fail"].error is not None
        assert by_name["promptfoo_secret_fail"].error.error_type == "EvalThresholdError"

        report_text = Path(by_name["promptfoo_secret_fail"].evidence[0].path).read_text(
            encoding="utf-8"
        )
        assert "leaked-eval-secret" not in report_text
        assert "***REDACTED***" in report_text
    finally:
        store.close()


@pytest.mark.integration
def test_explore_capture_compile_visual_qa_and_non_silent_healing(
    tmp_path: Path,
    local_test_server: Any,
    phase6_registry: PluginRegistry,
) -> None:
    cfg = QAMeshConfig(
        project_name="explore-e2e",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=phase6_registry, store=store)
    try:
        # 1. Multi-device persona swarm exploring storefront & compiling draft tests
        explore_run, explore_events = runner.run(
            engines=["explore"],
            suite_name="persona-swarm",
            engine_options_override={
                "explore": {
                    "mode": "web_explore",
                    "base_url": local_test_server.base_url,
                    "start_urls": ["/explore-home"],
                    "max_workers": 2,
                    "compile_draft": True,
                    "draft_format": "pytest",
                    "personas": [
                        {
                            "name": "desktop_power_user",
                            "viewport_width": 1280,
                            "viewport_height": 720,
                            "max_steps": 3,
                            "seed_inputs": {"coupon-input": "SAVE20"},
                        },
                        {
                            "name": "mobile_shopper",
                            "viewport_width": 390,
                            "viewport_height": 844,
                            "is_mobile": True,
                            "has_touch": True,
                            "max_steps": 2,
                        },
                    ],
                }
            },
        )
        assert explore_run.status == RunStatus.PASSED
        assert len(explore_events) == 2
        assert all(ev.metrics["steps_captured"] >= 2.0 for ev in explore_events)

        trace_ref = next(
            ref
            for ref in explore_events[0].evidence
            if ref.kind == EvidenceKind.REPORT and "exploration-trace.json" in ref.path
        )
        draft_ref = next(
            ref for ref in explore_events[0].evidence if ref.kind == EvidenceKind.ARTIFACT
        )
        draft_code = Path(draft_ref.path).read_text(encoding="utf-8")
        assert "def test_explored_desktop_power_user(" in draft_code

        # 2. Rewrite target_url to drifted DOM page (#legacy-checkout -> #renamed-checkout-v2)
        #    while keeping the step clicking #legacy-checkout with text "Continue Checkout".
        captured_trace = ExplorationTrace.model_validate(
            json.loads(Path(trace_ref.path).read_text(encoding="utf-8"))
        )
        checkout_steps = [s for s in captured_trace.steps if "legacy-checkout" in s.selector]
        assert checkout_steps, "Expected explorer to interact with #legacy-checkout button"
        drifted_trace = captured_trace.model_copy(
            update={
                "target_url": f"{local_test_server.base_url}/explore-drifted",
                "steps": [checkout_steps[0]],
            }
        )
        drifted_path = tmp_path / "drifted-trace.json"
        drifted_path.write_text(drifted_trace.model_dump_json(indent=2), encoding="utf-8")

        # Non-silent rule: replay MUST fail when selector disappears and emit HealingProposal
        replay_run, replay_events = runner.run(
            engines=["explore"],
            suite_name="replay-drifted",
            engine_options_override={
                "explore": {
                    "mode": "replay",
                    "replay_trace_path": str(drifted_path),
                }
            },
        )
        assert replay_run.status == RunStatus.FAILED
        assert replay_events[0].status == EventStatus.FAILED
        assert replay_events[0].metadata["original_failure_preserved"] is True
        proposals = replay_events[0].metadata["healing_proposals"]
        assert len(proposals) == 1
        assert proposals[0]["status"] == "pending_approval"
        assert any(
            tok in proposals[0]["proposed_selector"]
            for tok in ("renamed-checkout-v2", "submit-action", "Continue Checkout")
        )

        # 3. Visual QA broken image & occluded control detection
        vis_run, vis_events = runner.run(
            engines=["explore"],
            suite_name="visual-qa",
            engine_options_override={
                "explore": {
                    "mode": "web_explore",
                    "base_url": local_test_server.base_url,
                    "start_urls": ["/visual-qa-broken"],
                    "fail_on_visual_issues": True,
                    "personas": [{"name": "visual_auditor", "max_steps": 1}],
                }
            },
        )
        assert vis_run.status == RunStatus.FAILED
        assert vis_events[0].metrics["visual_issues"] >= 2.0
    finally:
        store.close()


@pytest.mark.integration
def test_mcp_phase5_6_tools_coverage_resources_and_author_governance(
    tmp_path: Path,
    local_test_server: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "data" / "qamesh.db"
    artifacts_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: mcp-phase5-6
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{artifacts_dir.as_posix()}"
mcp:
  permission_profile: execute
engines:
  explore:
    enabled: true
    options:
      mode: web_explore
      base_url: "{local_test_server.base_url}"
      start_urls: ["/explore-home"]
  evals:
    enabled: true
    options:
      mode: deterministic
      cases:
        - name: tone_check
          prompt: "Respond politely"
          actual_output: "Hello thank you"
          expected_output: "Hello thank you"
""",
        encoding="utf-8",
    )

    exec_server = create_mcp_server(
        config_path=cfg_path,
        root_dir=tmp_path,
        permission_profile=PermissionProfile.EXECUTE,
    )

    async def _run() -> None:
        tools = {t.name for t in await exec_server.list_tools()}
        assert {
            "identify_test_gaps",
            "run_k6_profile",
            "run_llm_evals",
            "explore_device",
            "analyse_visual_accessibility",
            "replay_exploration",
            "generate_test_draft",
        }.issubset(tools)
        resources = {str(r.uri) for r in await exec_server.list_resources()}
        assert {"qamesh://coverage", "qamesh://trends"}.issubset(resources)
        prompts = {p.name for p in await exec_server.list_prompts()}
        assert {"exploratory-charter", "eval-regression-review"}.issubset(prompts)

        eval_res = _extract_structured(await exec_server.call_tool("run_llm_evals", {}))
        assert eval_res["status"] == "passed"

        vis_res = _extract_structured(
            await exec_server.call_tool(
                "analyse_visual_accessibility",
                {"url": f"{local_test_server.base_url}/explore-details"},
            )
        )
        assert vis_res["status"] == "passed"

        exp_res = _extract_structured(
            await exec_server.call_tool(
                "explore_device",
                {"personas": [{"name": "mcp_explorer", "max_steps": 2}]},
            )
        )
        assert exp_res["status"] == "passed"
        trace_path = next(p for p in exp_res["evidence_paths"] if "exploration-trace.json" in p)

        # Without AUTHOR profile, returning draft text works, but writing disk file MUST be denied
        inline_draft = _extract_structured(
            await exec_server.call_tool("generate_test_draft", {"trace_path": trace_path})
        )
        assert inline_draft["written_to"] is None
        assert "def test_" in inline_draft["content"]

        from mcp.server.mcpserver.exceptions import ToolError

        with pytest.raises(ToolError):
            await exec_server.call_tool(
                "generate_test_draft",
                {
                    "trace_path": trace_path,
                    "output_path": "tests/generated/test_flow.py",
                    "approved": True,
                },
            )

        # With AUTHOR profile, caller-supplied approved=True alone fails without out-of-band token
        author_server = create_mcp_server(
            config_path=cfg_path,
            root_dir=tmp_path,
            permission_profile=PermissionProfile.AUTHOR,
        )
        with pytest.raises(ToolError, match="Trusted human authorization"):
            await author_server.call_tool(
                "generate_test_draft",
                {
                    "trace_path": trace_path,
                    "output_path": "tests/generated/test_flow.py",
                    "approved": True,
                },
            )

        monkeypatch.setenv("QAMESH_APPROVAL_TOKEN", "e2e-approval-secret")
        monkeypatch.setenv("QAMESH_APPROVER", "alice.qa@ci-host")

        # Sensitive / non-test destination blocked even with valid out-of-band token
        with pytest.raises(ToolError):
            await author_server.call_tool(
                "generate_test_draft",
                {
                    "trace_path": trace_path,
                    "output_path": "src/test_pwn.py",
                    "approval_token": "e2e-approval-secret",
                },
            )

        written_res = _extract_structured(
            await author_server.call_tool(
                "generate_test_draft",
                {
                    "trace_path": trace_path,
                    "output_path": "tests/generated/test_flow.py",
                    "approval_token": "e2e-approval-secret",
                },
            )
        )
        assert (tmp_path / "tests" / "generated" / "test_flow.py").is_file()
        assert written_res["written_to"] is not None
        assert written_res["approved_by"] == "alice.qa@ci-host"
        assert written_res["approved_at"] is not None

        gaps_res = _extract_structured(await exec_server.call_tool("identify_test_gaps", {}))
        assert gaps_res["discovered_routes"] >= 1

        cov_res = await exec_server.read_resource("qamesh://coverage")
        assert "untested_routes" in str(cov_res[0].content)
        trends_res = await exec_server.read_resource("qamesh://trends")
        assert "total_runs" in str(trends_res[0].content)

    asyncio.run(_run())
