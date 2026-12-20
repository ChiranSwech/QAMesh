"""Unit tests for Phase 7 notifiers, flakiness analytics, risk selection, and Plugin SDK."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from qamesh.core.config import EngineInstanceConfig, QAMeshConfig
from qamesh.core.contracts import NotificationPayload
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
)
from qamesh.core.plugins import PluginRegistry
from qamesh.core.reporting import analyze_flakiness, select_risk_based_tests
from qamesh.core.storage import SQLiteStore
from qamesh.engines.dummy import DummyEngineAdapter, DummyEnginePlugin
from qamesh.notifiers import (
    GitHubNotifierOptions,
    JiraNotifierOptions,
    SlackNotifier,
    SlackNotifierOptions,
    TeamsNotifierOptions,
    build_github_pr_comment_body,
    build_jira_issue_payload,
    build_slack_block_kit_payload,
    build_teams_adaptive_card,
)
from qamesh.sdk import (
    scaffold_plugin_project,
    verify_engine_adapter_contract,
    verify_notifier_plugin_contract,
)


def _sample_failed_payload() -> NotificationPayload:
    run = RunRecord(
        run_id="r-notify-1",
        project_name="shop",
        environment="ci",
        engines=["api"],
        status=RunStatus.FAILED,
        trace_id="11111111222222223333333344444444",
        duration_ms=1250.0,
        total_events=2,
        passed_events=1,
        failed_events=1,
    )
    ev = EventSchemaV1(
        run_id=run.run_id,
        trace_id=run.trace_id,
        engine_name="api",
        layer=LayerType.API,
        suite_name="checkout",
        test_case="test_submit_order",
        status=EventStatus.FAILED,
        error=ExecutionError(error_type="StatusError", message="Expected 201 got 500"),
    )
    return NotificationPayload(run=run, events=(ev,))


def test_notifier_payload_builders_and_validation() -> None:
    payload = _sample_failed_payload()
    fp = payload.events[0].error_fingerprint
    assert fp is not None

    slack_body = build_slack_block_kit_payload(
        payload,
        SlackNotifierOptions(
            webhook_url="https://hooks.slack.test/T1/B1", dashboard_url="http://dash"
        ),
    )
    assert slack_body["blocks"][0]["type"] == "header"
    assert fp in str(slack_body["blocks"])
    assert "http://dash/#/runs/r-notify-1" in str(slack_body["blocks"])

    teams_card = build_teams_adaptive_card(
        payload,
        TeamsNotifierOptions(webhook_url="https://teams.test/webhook", dashboard_url="http://dash"),
    )
    assert teams_card["attachments"][0]["content"]["type"] == "AdaptiveCard"
    assert fp in str(teams_card)

    with pytest.raises(ValueError, match="requires either"):
        JiraNotifierOptions(base_url="https://jira.test", project_key="QA")
    jira_opts = JiraNotifierOptions(
        base_url="https://jira.test",
        project_key="QA",
        email="qa@example.com",
        api_token="jira-secret",
    )
    jira_issue = build_jira_issue_payload(
        opts=jira_opts,
        payload=payload,
        cluster={
            "fingerprint": fp,
            "count": 1,
            "error_type": "StatusError",
            "message": "Expected 201 got 500",
            "test_cases": ["checkout::test_submit_order"],
            "evidence_paths": [".qamesh/artifacts/log.json"],
        },
    )
    assert f"qamesh-fp-{fp}" in jira_issue["fields"]["labels"]

    gh_opts = GitHubNotifierOptions(
        repository="acme/shop",
        pr_number=42,
        token="gh-secret",
        dashboard_url="http://dash",
    )
    gh_md = build_github_pr_comment_body(payload, gh_opts)
    assert gh_opts.sticky_marker in gh_md
    assert fp in gh_md


def test_flakiness_analytics_and_risk_based_test_selection(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "analytics.db")
    store.initialize()
    try:
        # Run 1..4: flaky_login flips P -> F -> P -> F; broken_pay stays F; stable_home stays P
        outcomes = [
            ("r1", EventStatus.PASSED, EventStatus.FAILED, EventStatus.PASSED),
            ("r2", EventStatus.FAILED, EventStatus.FAILED, EventStatus.PASSED),
            ("r3", EventStatus.PASSED, EventStatus.FAILED, EventStatus.PASSED),
            ("r4", EventStatus.FAILED, EventStatus.FAILED, EventStatus.PASSED),
        ]
        for rid, s_flake, s_broken, s_stable in outcomes:
            run = RunRecord(
                run_id=rid,
                project_name="analytics-proj",
                engines=["playwright", "api"],
                status=RunStatus.FAILED,
                total_events=3,
                passed_events=int(s_flake == EventStatus.PASSED)
                + int(s_stable == EventStatus.PASSED),
                failed_events=int(s_flake == EventStatus.FAILED) + 1,
            )
            store.create_run(run)
            store.save_events(
                [
                    EventSchemaV1(
                        run_id=rid,
                        trace_id=run.trace_id,
                        engine_name="playwright",
                        layer=LayerType.WEB,
                        suite_name="auth",
                        test_case="test_flaky_login",
                        status=s_flake,
                    ),
                    EventSchemaV1(
                        run_id=rid,
                        trace_id=run.trace_id,
                        engine_name="api",
                        layer=LayerType.API,
                        suite_name="billing",
                        test_case="test_broken_payment",
                        status=s_broken,
                    ),
                    EventSchemaV1(
                        run_id=rid,
                        trace_id=run.trace_id,
                        engine_name="playwright",
                        layer=LayerType.WEB,
                        suite_name="home",
                        test_case="test_stable_home",
                        status=s_stable,
                    ),
                ]
            )

        report = analyze_flakiness(store, limit=10)
        assert report.runs_analyzed == 4
        assert report.flaky_tests == 1
        assert report.consistently_failing_tests == 1
        assert report.stable_tests == 1

        by_case = {ins.test_case: ins for ins in report.insights}
        assert by_case["test_flaky_login"].classification == "flaky"
        assert by_case["test_flaky_login"].transitions == 3
        assert by_case["test_flaky_login"].flake_rate == 1.0
        assert by_case["test_broken_payment"].classification == "consistently_failing"

        registry = PluginRegistry()
        registry.register_plugin(DummyEnginePlugin(), name="dummy")
        cfg = QAMeshConfig(
            project_name="analytics-proj",
            engines={
                "api": EngineInstanceConfig(
                    enabled=True,
                    options={"requests": [{"name": "test_broken_payment", "url": "/payments"}]},
                )
            },
        )
        risk = select_risk_based_tests(
            config=cfg,
            registry=registry,
            store=store,
            root_dir=tmp_path,
            changed_files=["src/services/payment_controller.py"],
        )
        assert risk.selected[0].test_filter == "test_broken_payment"
        assert risk.selected[0].risk_score > risk.selected[-1].risk_score
        assert risk.recommended_steps
    finally:
        store.close()


def test_plugin_sdk_verification_and_scaffold(tmp_path: Path) -> None:
    verify_engine_adapter_contract(
        DummyEngineAdapter(),
        sample_options={"scenario": "pass"},
        invalid_options={"scenario": "bad_value"},
    )
    verify_notifier_plugin_contract(
        SlackNotifier(),
        sample_config={"webhook_url": "https://hooks.slack.test/T/B", "notify_on": "on_error"},
        invalid_config={"webhook_url": ""},
    )

    scaffold_res = scaffold_plugin_project(
        "custom_telemetry",
        output_dir=tmp_path,
        kind="both",
        layer="api",
    )
    pkg_dir = Path(scaffold_res["project_root"])
    assert (pkg_dir / "pyproject.toml").is_file()
    assert (pkg_dir / "tests" / "test_contract.py").is_file()

    # Load generated plugin module and verify both EngineAdapter and NotifierPlugin contracts
    plugin_file = pkg_dir / "src" / "qamesh_custom_telemetry" / "plugin.py"
    spec = importlib.util.spec_from_file_location("qamesh_custom_telemetry_plugin", plugin_file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qamesh_custom_telemetry_plugin"] = mod
    spec.loader.exec_module(mod)

    verify_engine_adapter_contract(mod.CustomTelemetryEngine(), invalid_options={"bad": True})
    verify_notifier_plugin_contract(mod.CustomTelemetryNotifier(), invalid_config={"bad": True})
