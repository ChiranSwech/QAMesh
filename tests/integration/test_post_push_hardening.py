"""Focused regression tests for post-push hardening across all five priority areas."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.contracts import (
    EngineAdapter,
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    LayerType,
    RunRecord,
    RunStatus,
    new_span_id,
    redact_path,
)
from qamesh.core.execution import (
    ExecutionConflictError,
    ExecutionRunner,
    PermissionDeniedError,
    compute_file_sha256,
    is_pid_alive,
    validate_healing_patch_target,
)
from qamesh.core.plugins import PluginRegistry
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.core.reporting import (
    build_run_report,
    build_standalone_html_from_store,
    correlate_trace_evidence,
    format_run_report_markdown,
    inspect_failure_event,
)
from qamesh.core.reporting.reports import read_evidence_excerpt
from qamesh.core.storage import SQLiteStore


def _cfg(
    tmp_path: Path,
    *,
    cancel_grace_seconds: float = 0.15,
    worker_isolation: str = "thread",
    isolated_engines: list[str] | None = None,
) -> QAMeshConfig:
    return QAMeshConfig(
        project_name="post-push-hardening",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "hardening.db"),
        execution=ExecutionConfig(
            artifacts_dir=tmp_path / "artifacts",
            cancel_grace_seconds=cancel_grace_seconds,
            worker_isolation=worker_isolation,  # type: ignore[arg-type]
            isolated_engines=isolated_engines or [],
        ),
    )


def _reg(adapter: EngineAdapter, name: str | None = None) -> PluginRegistry:
    registry = PluginRegistry()

    class _Plug:
        @hookimpl
        def qamesh_register_engines(self) -> list[EngineAdapter]:
            return [adapter]

    registry.register_plugin(_Plug(), name=name or adapter.metadata.name)
    return registry


class UncooperativeSideEffectAdapter:
    """Module-level EngineAdapter that writes side-effect heartbeats while ignoring cancel."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="uncoop_isolated",
            version="0.1.0",
            layer=LayerType.CORE,
            description="Test adapter performing external side effects past timeout",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        marker_file = Path(str(request.options["marker_file"]))
        pid_file = Path(str(request.options["pid_file"]))
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

        ev = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case="partial_before_timeout",
            status=EventStatus.PASSED,
            environment=request.environment,
        )
        context.emit(ev)

        ignore_cancel = bool(request.options.get("ignore_cancel", True))
        total_seconds = float(request.options.get("sleep_seconds", 30.0))
        deadline = time.monotonic() + total_seconds
        tick = 0
        while time.monotonic() < deadline:
            if not ignore_cancel:
                context.check_cancelled()
            tick += 1
            with marker_file.open("a", encoding="utf-8") as handle:
                handle.write(f"tick:{tick}\n")
                handle.flush()
            time.sleep(0.05)

        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[ev],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        marker = context.artifacts_dir / "teardown.ran"
        marker.write_text("teardown_ok", encoding="utf-8")


@pytest.mark.integration
def test_runner_cooperative_cancellation_and_no_contradictory_terminal_events(
    tmp_path: Path,
) -> None:
    timeline: list[str] = []

    class _CoopLatePassAdapter:
        @property
        def metadata(self) -> EngineMetadata:
            return EngineMetadata(
                name="coop_late_pass",
                version="1.0.0",
                layer=LayerType.CORE,
                description="Cooperative adapter returning PASSED even after timeout fired",
            )

        def validate_config(self, config: dict[str, Any]) -> None:
            _ = config

        def setup(self, context: EngineContext) -> None:
            _ = context
            timeline.append("setup")

        def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
            timeline.append("execute_start")
            context.cancel_event.wait(timeout=5.0)
            partial_ok = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                engine_name=self.metadata.name,
                layer=self.metadata.layer,
                suite_name=request.suite_name,
                test_case="partial_before_cancel",
                status=EventStatus.PASSED,
            )
            timeline.append("execute_end")
            # Intentionally return RunStatus.PASSED + error to check dedup and status safety
            return EngineResult(
                engine_name=self.metadata.name,
                status=RunStatus.PASSED,
                events=[partial_ok],
                exit_code=0,
            )

        def teardown(self, context: EngineContext) -> None:
            _ = context
            timeline.append("teardown")

    cfg = _cfg(tmp_path, cancel_grace_seconds=1.0)
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=_reg(_CoopLatePassAdapter()), store=store)
    try:
        run, events = runner.run(engines=["coop_late_pass"], timeout_seconds=0.15)
        assert run.status == RunStatus.ERROR
        assert run.metadata.get("execution_unresolved") is None
        assert run.metadata["termination_modes"]["coop_late_pass"] == "cooperative_cancelled"
        assert timeline == ["setup", "execute_start", "execute_end", "teardown"]
        assert any(
            ev.status == EventStatus.ERROR and ev.error and ev.error.error_type == "TimeoutError"
            for ev in events
        )
        assert sum(1 for ev in events if ev.status == EventStatus.ERROR) == 1
    finally:
        store.close()


@pytest.mark.integration
@pytest.mark.parametrize("block_in_setup", [False, True])
def test_runner_uncooperative_worker_defers_teardown_and_blocks_conflicts(
    tmp_path: Path,
    block_in_setup: bool,
) -> None:
    gate = threading.Event()
    state_lock = threading.Lock()
    active_count = 0
    concurrent_teardown_saw_active = False
    timeline: list[str] = []
    teardown_finished = threading.Event()
    worker_entered = threading.Event()

    class _BlockingAdapter:
        @property
        def metadata(self) -> EngineMetadata:
            return EngineMetadata(
                name=f"block_{'setup' if block_in_setup else 'exec'}",
                version="1.0.0",
                layer=LayerType.CORE,
                description="Uncooperative blocking test adapter",
                capabilities=frozenset({EngineCapability.EXECUTE}),
            )

        def validate_config(self, config: dict[str, Any]) -> None:
            _ = config

        def setup(self, context: EngineContext) -> None:
            nonlocal active_count
            with state_lock:
                active_count += 1
                timeline.append("setup_start")
            try:
                if block_in_setup:
                    worker_entered.set()
                    gate.wait(timeout=30.0)
                    context.emit(
                        EventSchemaV1(
                            run_id=context.run_id,
                            trace_id=context.trace_id,
                            engine_name=self.metadata.name,
                            layer=self.metadata.layer,
                            suite_name="s",
                            test_case="late_setup_event",
                            status=EventStatus.PASSED,
                        )
                    )
            finally:
                with state_lock:
                    active_count -= 1
                    timeline.append("setup_end")

        def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
            nonlocal active_count
            with state_lock:
                active_count += 1
                timeline.append("execute_start")
            try:
                if not block_in_setup:
                    worker_entered.set()
                    gate.wait(timeout=30.0)
                    context.emit(
                        EventSchemaV1(
                            run_id=request.run_id,
                            trace_id=request.trace_id,
                            engine_name=self.metadata.name,
                            layer=self.metadata.layer,
                            suite_name=request.suite_name,
                            test_case="late_exec_event",
                            status=EventStatus.PASSED,
                        )
                    )
                return EngineResult(
                    engine_name=self.metadata.name,
                    status=RunStatus.PASSED,
                    events=[],
                    exit_code=0,
                )
            finally:
                with state_lock:
                    active_count -= 1
                    timeline.append("execute_end")

        def teardown(self, context: EngineContext) -> None:
            nonlocal concurrent_teardown_saw_active
            _ = context
            with state_lock:
                if active_count > 0:
                    concurrent_teardown_saw_active = True
                timeline.append("teardown")
            teardown_finished.set()

    adapter = _BlockingAdapter()
    cfg = _cfg(tmp_path, cancel_grace_seconds=0.2)
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=_reg(adapter), store=store)
    eng_name = adapter.metadata.name

    try:
        run, events = runner.run(engines=[eng_name], timeout_seconds=0.15)
        assert worker_entered.is_set()
        assert not gate.is_set()
        assert run.status == RunStatus.ERROR
        assert run.metadata.get("execution_unresolved") is True
        assert run.metadata.get("workers_still_stopping") == [eng_name]
        assert run.metadata.get("teardown_pending") == [eng_name]
        assert run.metadata["termination_modes"][eng_name] == "unresolved_worker_still_stopping"
        assert "teardown" not in timeline
        assert concurrent_teardown_saw_active is False
        assert any(
            ev.error is not None and ev.error.error_type == "WorkerCancellationTimeoutError"
            for ev in events
        )

        # Subsequent execution on the still-running engine MUST be blocked pre-flight
        with pytest.raises(ExecutionConflictError, match="still stopping"):
            runner.run(engines=[eng_name], timeout_seconds=0.5)

        # Releasing the blocked worker triggers safe deferred teardown without late event writes
        gate.set()
        assert teardown_finished.wait(timeout=3.0)
        assert concurrent_teardown_saw_active is False
        assert timeline[-1] == "teardown"
        persisted = store.list_events(run.run_id)
        assert not any(ev.test_case in {"late_setup_event", "late_exec_event"} for ev in persisted)

        # Once worker & deferred teardown completed, a fresh run succeeds cleanly
        gate.set()
        run2, _ = runner.run(engines=[eng_name], timeout_seconds=1.0)
        assert run2.status == RunStatus.PASSED
    finally:
        gate.set()
        teardown_finished.wait(timeout=2.0)
        store.close()


@pytest.mark.integration
def test_runner_process_isolation_hard_terminates_uncooperative_worker(
    tmp_path: Path,
) -> None:
    marker_file = tmp_path / "external_side_effect.log"
    pid_file = tmp_path / "worker.pid"
    adapter = UncooperativeSideEffectAdapter()
    cfg = _cfg(tmp_path, cancel_grace_seconds=0.15, worker_isolation="process")
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=_reg(adapter), store=store)

    try:
        run, events = runner.run(
            engines=["uncoop_isolated"],
            timeout_seconds=8.0,
            engine_options_override={
                "uncoop_isolated": {
                    "marker_file": str(marker_file),
                    "pid_file": str(pid_file),
                    "ignore_cancel": True,
                    "sleep_seconds": 30.0,
                }
            },
        )
        assert run.status == RunStatus.ERROR
        assert run.metadata.get("execution_unresolved") is None
        assert (
            run.metadata["termination_modes"]["uncoop_isolated"] == "hard_process_tree_terminated"
        )
        assert any(ev.test_case == "partial_before_timeout" for ev in events)
        assert any(
            ev.status == EventStatus.ERROR and ev.error and ev.error.error_type == "TimeoutError"
            for ev in events
        )
        assert pid_file.is_file()
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        assert not is_pid_alive(child_pid)

        # Confirm NO further external side-effect ticks occur after run finalization
        lines_at_return = (
            marker_file.read_text(encoding="utf-8").splitlines() if marker_file.is_file() else []
        )
        time.sleep(0.25)
        lines_later = (
            marker_file.read_text(encoding="utf-8").splitlines() if marker_file.is_file() else []
        )
        assert lines_later == lines_at_return

        # Subsequent isolated execution runs immediately with cooperative finish
        run2, events2 = runner.run(
            engines=["uncoop_isolated"],
            timeout_seconds=8.0,
            engine_options_override={
                "uncoop_isolated": {
                    "marker_file": str(tmp_path / "m2.log"),
                    "pid_file": str(tmp_path / "p2.pid"),
                    "ignore_cancel": False,
                    "sleep_seconds": 0.05,
                }
            },
        )
        assert run2.status == RunStatus.PASSED
        assert (
            cfg.execution.artifacts_dir / run2.run_id / "uncoop_isolated" / "teardown.ran"
        ).is_file()
        assert len(events2) == 1
    finally:
        store.close()


@pytest.mark.integration
def test_runner_keyboard_interrupt_marks_unresolved_when_worker_ignores_cancel(
    tmp_path: Path,
) -> None:
    gate = threading.Event()
    td_done = threading.Event()

    class _KBIgnoreAdapter:
        @property
        def metadata(self) -> EngineMetadata:
            return EngineMetadata(
                name="kb_ignore",
                version="1.0.0",
                layer=LayerType.CORE,
                description="Adapter ignoring cancel until released after KeyboardInterrupt",
            )

        def validate_config(self, config: dict[str, Any]) -> None:
            _ = config

        def setup(self, context: EngineContext) -> None:
            _ = context

        def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
            context.emit(
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="partial_before_kb",
                    status=EventStatus.PASSED,
                )
            )
            gate.wait(timeout=5.0)
            return EngineResult(
                engine_name=self.metadata.name,
                status=RunStatus.PASSED,
                events=[],
                exit_code=0,
            )

        def teardown(self, context: EngineContext) -> None:
            _ = context
            td_done.set()

    adapter = _KBIgnoreAdapter()
    cfg = _cfg(tmp_path, cancel_grace_seconds=0.1)
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=_reg(adapter), store=store)

    orig_wait = threading.Event.wait
    calls = 0

    def _raise_kb_once(self: threading.Event, timeout: float | None = None) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return orig_wait(self, timeout=timeout)

    try:
        with (
            patch.object(threading.Event, "wait", _raise_kb_once),
            pytest.raises(KeyboardInterrupt),
        ):
            runner.run(engines=["kb_ignore"], timeout_seconds=5.0)

        runs = store.list_runs(limit=5)
        assert len(runs) == 1
        assert runs[0].status == RunStatus.INTERRUPTED
        assert runs[0].metadata.get("interrupted") is True
        assert runs[0].metadata.get("execution_unresolved") is True
        assert runs[0].metadata.get("workers_still_stopping") == ["kb_ignore"]
        assert td_done.is_set() is False
    finally:
        gate.set()
        td_done.wait(timeout=2.0)
        store.close()


@pytest.mark.integration
def test_evidence_path_redaction_before_sqlite_persistence_and_retrieval_works(
    tmp_path: Path,
) -> None:
    import httpx

    from qamesh.dashboard import create_dashboard_server, export_static_bundle
    from qamesh.engines.api import ApiEnginePlugin
    from qamesh.mcp.service import QAMeshMCPService

    cfg_path = tmp_path / "qamesh.yaml"
    db_path = tmp_path / "qamesh.db"
    art_dir = tmp_path / "artifacts"
    cfg_path.write_text(
        f"""
version: "1"
project_name: ev-path-sec
environment: test
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{art_dir.as_posix()}"
engines:
  api:
    enabled: true
""",
        encoding="utf-8",
    )

    nested_dir = (
        art_dir / "token=dirSecret_111" / "Bearer hdrTok_222" / "nested_api_key=dirSecret_333"
    )
    nested_dir.mkdir(parents=True)
    secret_file = (
        nested_dir / "trace_Bearer_fileTok_444_api_key=fileKey_555_sk-liveSecret1234567890.log"
    )
    secret_file.write_text("Authorization: Bearer body-secret-666\nok_line\n", encoding="utf-8")
    file_sha = compute_file_sha256(secret_file)

    bearer_dir_only = art_dir / "Bearer myBearerDir_777"
    bearer_dir_only.mkdir(parents=True)
    second_file = bearer_dir_only / "api_key=hiddenFile_888.txt"
    second_file.write_text("status=ok\n", encoding="utf-8")

    # Verify redact_path retains nested structure while sanitizing all secrets
    sanitized_display = redact_path(str(secret_file))
    assert sanitized_display.endswith(".log")
    assert "nested_api_key=***REDACTED***" in sanitized_display
    for leaked in (
        "dirSecret_111",
        "hdrTok_222",
        "dirSecret_333",
        "fileTok_444",
        "fileKey_555",
        "sk-liveSecret1234567890",
        "myBearerDir_777",
        "hiddenFile_888",
    ):
        assert leaked not in sanitized_display
        assert leaked not in redact_path(str(second_file))

    store = SQLiteStore(db_path)
    store.initialize()
    try:
        run_rec = RunRecord(
            run_id="r_ev_persist",
            project_name="ev-path-sec",
            engines=["api"],
            status=RunStatus.FAILED,
            total_events=1,
            failed_events=1,
        )
        ev = EventSchemaV1(
            event_id="ev_persist_1",
            run_id=run_rec.run_id,
            trace_id=run_rec.trace_id,
            engine_name="api",
            layer=LayerType.API,
            suite_name="sec",
            test_case="test_nested_secret_path",
            status=EventStatus.FAILED,
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(secret_file),
                    media_type="text/plain",
                    sha256=file_sha,
                    description="Log path test",
                    metadata={"auth_token": "meta-secret-999"},
                ),
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(second_file),
                    media_type="text/plain",
                    sha256=compute_file_sha256(second_file),
                ),
            ],
        )
        store.create_run(run_rec)
        store.save_events([ev])

        # Hydrated EvidenceRef from SQLite must NEVER contain unredacted path secrets
        hydrated = store.get_event("ev_persist_1")
        assert hydrated is not None
        assert len(hydrated.evidence) == 2
        assert hydrated.evidence[0].path == hydrated.evidence[0].display_path
        assert "***REDACTED***" in hydrated.evidence[0].path

        # Read excerpt, integrity verification, reports, MCP, HTML & bundle all retrieve file!
        excerpt = read_evidence_excerpt(
            hydrated.evidence[0], root_dir=tmp_path, allowed_dirs=(art_dir, tmp_path)
        )
        assert excerpt.exists is True
        assert excerpt.integrity_verified is True
        assert excerpt.excerpt is not None and "ok_line" in excerpt.excerpt
        assert "body-secret-666" not in excerpt.excerpt

        md = format_run_report_markdown(build_run_report(run_rec, [hydrated]))
        insp = inspect_failure_event(
            store, run_id=run_rec.run_id, root_dir=tmp_path, allowed_dirs=(art_dir, tmp_path)
        )
        corr = correlate_trace_evidence(
            store, run_id=run_rec.run_id, root_dir=tmp_path, allowed_dirs=(art_dir, tmp_path)
        )
        html_out = build_standalone_html_from_store(
            store, run_id=run_rec.run_id, artifacts_dir=art_dir, root_dir=tmp_path
        )
        bundle_dir = tmp_path / "bundle"
        reg = PluginRegistry()
        reg.register_plugin(ApiEnginePlugin(), name="api")
        export_static_bundle(
            QAMeshConfig(
                project_name="ev-path-sec",
                storage=StorageConfig(sqlite_path=db_path),
                execution=ExecutionConfig(artifacts_dir=art_dir),
            ),
            store,
            reg,
            output_dir=bundle_dir,
            root_dir=tmp_path,
        )
        bundle_files = "\n".join(p.name for p in bundle_dir.rglob("*"))
        bundle_text = "\n".join(
            p.read_text(encoding="utf-8", errors="ignore")
            for p in bundle_dir.rglob("*")
            if p.is_file()
        )
    finally:
        store.close()

    # Verify ZERO secrets inside raw SQLite database columns or raw database bytes
    raw_con = sqlite3.connect(str(db_path))
    try:
        db_paths = [r[0] for r in raw_con.execute("SELECT path FROM evidence").fetchall()]
    finally:
        raw_con.close()
    raw_db_bytes = db_path.read_bytes()

    mcp_res = json.dumps(
        QAMeshMCPService(config_path=cfg_path, root_dir=tmp_path).inspect_failure(
            run_id="r_ev_persist"
        )
    )
    all_surfaces = (
        "\n".join(db_paths)
        + md
        + insp.model_dump_json()
        + corr.model_dump_json()
        + html_out
        + bundle_files
        + bundle_text
        + mcp_res
    )
    for leaked in (
        "dirSecret_111",
        "hdrTok_222",
        "dirSecret_333",
        "fileTok_444",
        "fileKey_555",
        "sk-liveSecret1234567890",
        "myBearerDir_777",
        "hiddenFile_888",
        "body-secret-666",
        "meta-secret-999",
    ):
        assert leaked not in all_surfaces
        assert leaked.encode("utf-8") not in raw_db_bytes

    # Dashboard /api/evidence/<id> still serves redacted contents 200 OK via internal lookup
    cfg_loaded = QAMeshConfig(
        project_name="ev-path-sec",
        storage=StorageConfig(sqlite_path=db_path),
        execution=ExecutionConfig(artifacts_dir=art_dir),
    )
    dash = create_dashboard_server(
        cfg_loaded, host="127.0.0.1", port=0, root_dir=tmp_path, auth_token="dash-ev-tok"
    )
    t_dash = threading.Thread(target=dash.serve_forever, daemon=True)
    t_dash.start()
    try:
        ev_id = ev.evidence[0].evidence_id
        resp = httpx.get(
            f"{dash.url}/api/evidence/{ev_id}",
            headers={"Authorization": "Bearer dash-ev-tok"},
            timeout=5.0,
        )
        assert resp.status_code == HTTPStatus.OK
        assert "ok_line" in resp.text
        assert "body-secret-666" not in resp.text

        # Tampering file on disk MUST trigger SHA-256 409 Conflict even through redacted lookup
        secret_file.write_text("tampered content", encoding="utf-8")
        resp_tamper = httpx.get(
            f"{dash.url}/api/evidence/{ev_id}",
            headers={"Authorization": "Bearer dash-ev-tok"},
            timeout=5.0,
        )
        assert resp_tamper.status_code == HTTPStatus.CONFLICT
    finally:
        dash.shutdown()
        dash.close()
        t_dash.join(timeout=2.0)


@pytest.mark.integration
def test_healing_yaml_target_restrictions_and_approval_identity_provenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import yaml

    from qamesh.engines.explore import HealingProposal, apply_or_update_healing_proposal
    from qamesh.mcp.service import QAMeshMCPService

    # 1. Valid YAML test suite under tests/ and suites/ is permitted and cleanly patched
    tests_dir = tmp_path / "tests"
    suites_dir = tmp_path / "suites"
    tests_dir.mkdir()
    suites_dir.mkdir()

    yaml_suite = tests_dir / "checkout.yaml"
    yaml_suite.write_text(
        "scenarios:\n  - name: checkout\n    actions:\n"
        "      - action: click\n        selector: '#old-cta'\n",
        encoding="utf-8",
    )
    assert validate_healing_patch_target(yaml_suite, root_dir=tmp_path) == yaml_suite.resolve()

    # Preserve Python and TS test/spec healing targets
    py_test = tests_dir / "test_checkout.py"
    py_test.write_text("def test_c(): pass\n", encoding="utf-8")
    ts_spec = suites_dir / "login.spec.ts"
    ts_spec.write_text("test('login', () => {});\n", encoding="utf-8")
    assert validate_healing_patch_target(py_test, root_dir=tmp_path) == py_test.resolve()
    assert validate_healing_patch_target(ts_spec, root_dir=tmp_path) == ts_spec.resolve()

    # Reject YAML outside test dirs, CI workflows, K8s manifests, app configs & symlinks
    root_yaml = tmp_path / "checkout.yaml"
    root_yaml.write_text(yaml_suite.read_text(encoding="utf-8"), encoding="utf-8")
    ci_yaml = tests_dir / "ci.yml"
    ci_yaml.write_text(
        "on:\n  push:\njobs:\n  build:\n    runs-on: ubuntu-latest\n",
        encoding="utf-8",
    )
    k8s_yaml = tests_dir / "deployment.yaml"
    k8s_yaml.write_text("apiVersion: apps/v1\nkind: Deployment\nspec: {}\n", encoding="utf-8")
    app_cfg = tests_dir / "app-config.yaml"
    app_cfg.write_text("database:\n  host: localhost\nserver:\n  port: 8080\n", encoding="utf-8")
    unrelated_yaml = tests_dir / "random.yaml"
    unrelated_yaml.write_text("feature_flag: true\ntimeout_ms: 500\n", encoding="utf-8")

    for bad_target in (root_yaml, ci_yaml, k8s_yaml, app_cfg, unrelated_yaml):
        with pytest.raises(ValueError):
            validate_healing_patch_target(bad_target, root_dir=tmp_path)

    # Reject workspace escape & symlinks if OS allows creating symlinks
    with pytest.raises(ValueError):
        validate_healing_patch_target(Path("../outside.yaml"), root_dir=tmp_path)

    sym_candidate = tests_dir / "sym_suite.yaml"
    try:
        os.symlink(yaml_suite, sym_candidate)
    except OSError:
        sym_candidate = None
    if sym_candidate is not None and sym_candidate.is_symlink():
        with pytest.raises(ValueError, match="Symlink"):
            validate_healing_patch_target(sym_candidate, root_dir=tmp_path)

    # 2. Approval identity provenance: trusted vs caller-supplied vs missing
    prop_file = tmp_path / "healing-proposals.json"
    prop = HealingProposal(
        proposal_id="hp_yaml_1",
        target_step_index=1,
        target_test="tests/checkout.yaml",
        original_selector="#old-cta",
        proposed_selector='[data-testid="new-cta"]',
        confidence=0.95,
        strategy="data_testid",
        rationale="Replaced fragile id selector",
        patch_diff="- #old-cta\n+ [data-testid='new-cta']",
    )
    prop_file.write_text(json.dumps({"healing_proposals": [prop.model_dump(mode="json")]}))

    monkeypatch.setenv("QAMESH_APPROVAL_TOKEN", "prov-secret-123")
    monkeypatch.delenv("QAMESH_APPROVER", raising=False)

    # Caller-supplied identity with shared token ONLY -> explicitly marked unverified claim
    claimed_res = apply_or_update_healing_proposal(
        proposal_file=prop_file,
        root_dir=tmp_path,
        proposal_id="hp_yaml_1",
        approval_token="prov-secret-123",
        channel="mcp",
        actor="spoofed@corp",
    )
    assert claimed_res["status"] == "approved"
    assert claimed_res["approved_identity_verified"] is False
    assert claimed_res["approved_identity_source"] == "caller_claimed"
    assert claimed_res["claimed_approver"] == "spoofed@corp"
    assert claimed_res["approved_by"] == "unverified:spoofed@corp"

    # Mutating provenance field after approval triggers digest mismatch
    raw_doc = json.loads(prop_file.read_text(encoding="utf-8"))
    raw_doc["healing_proposals"][0]["approved_identity_verified"] = True
    prop_file.write_text(json.dumps(raw_doc), encoding="utf-8")
    with pytest.raises(PermissionDeniedError, match="integrity check failed"):
        apply_or_update_healing_proposal(
            proposal_file=prop_file,
            root_dir=tmp_path,
            proposal_id="hp_yaml_1",
            target_file=yaml_suite,
            apply_patch=True,
            approval_token="prov-secret-123",
            channel="mcp",
        )
    # Restore genuine provenance and apply patch onto YAML suite cleanly
    raw_doc["healing_proposals"][0]["approved_identity_verified"] = False
    prop_file.write_text(json.dumps(raw_doc), encoding="utf-8")
    applied = apply_or_update_healing_proposal(
        proposal_file=prop_file,
        root_dir=tmp_path,
        proposal_id="hp_yaml_1",
        target_file=yaml_suite,
        apply_patch=True,
        approval_token="prov-secret-123",
        channel="mcp",
    )
    assert applied["status"] == "applied"
    parsed_yaml = yaml.safe_load(yaml_suite.read_text(encoding="utf-8"))
    assert parsed_yaml["scenarios"][0]["actions"][0]["selector"] == '[data-testid="new-cta"]'

    # Host-asserted QAMESH_APPROVER overrides caller spoofing but remains verified=False
    prop2 = prop.model_copy(update={"proposal_id": "hp_trusted_2"})
    prop2_file = tmp_path / "healing-trusted.json"
    prop2_file.write_text(json.dumps({"healing_proposals": [prop2.model_dump(mode="json")]}))
    monkeypatch.setenv("QAMESH_APPROVER", "lead.qa@trusted-host")
    trusted_res = apply_or_update_healing_proposal(
        proposal_file=prop2_file,
        root_dir=tmp_path,
        proposal_id="hp_trusted_2",
        approval_token="prov-secret-123",
        channel="mcp",
        actor="spoofed@corp",
    )
    assert trusted_res["approved_by"] == "lead.qa@trusted-host"
    assert trusted_res["approved_identity_verified"] is False
    assert trusted_res["approved_identity_source"] == "host_env"
    assert trusted_res["approved_identity_assurance"] == "host_env_asserted"
    assert trusted_res["claimed_approver"] == "spoofed@corp"

    # Missing identity fails cleanly when env & OS identity are absent and no approver given
    prop3 = prop.model_copy(update={"proposal_id": "hp_missing_3"})
    prop3_file = tmp_path / "healing-missing.json"
    prop3_file.write_text(json.dumps({"healing_proposals": [prop3.model_dump(mode="json")]}))
    monkeypatch.delenv("QAMESH_APPROVER", raising=False)
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("USERNAME", raising=False)
    with (
        patch("qamesh.core.execution.approval._get_kernel_os_username", return_value=None),
        patch("getpass.getuser", return_value=""),
        pytest.raises(PermissionDeniedError, match="Unable to resolve"),
    ):
        apply_or_update_healing_proposal(
            proposal_file=prop3_file,
            root_dir=tmp_path,
            proposal_id="hp_missing_3",
            approval_token="prov-secret-123",
            channel="mcp",
        )

    # Invalid token & MCP approved=True self-authorization both blocked
    with pytest.raises(PermissionDeniedError, match="Invalid approval_token"):
        apply_or_update_healing_proposal(
            proposal_file=prop3_file,
            root_dir=tmp_path,
            proposal_id="hp_missing_3",
            approval_token="wrong-secret",
            channel="mcp",
        )
    author_cfg = tmp_path / "qamesh.yaml"
    author_cfg.write_text("version: '1'\nmcp:\n  permission_profile: author\n", encoding="utf-8")
    trace_file = tmp_path / "artifacts" / "trace.json"
    trace_file.parent.mkdir(parents=True, exist_ok=True)
    trace_file.write_text(
        json.dumps({"target_url": "http://127.0.0.1", "persona": "p", "steps": []}),
        encoding="utf-8",
    )
    svc = QAMeshMCPService(config_path=author_cfg, root_dir=tmp_path)
    with pytest.raises(PermissionDeniedError, match="Trusted human authorization"):
        svc.approve_healing_proposal(
            proposal_path=str(prop3_file),
            proposal_id="hp_missing_3",
            approved=True,
        )
    with pytest.raises(PermissionDeniedError, match="Trusted human authorization"):
        svc.generate_test_draft(
            trace_path=str(trace_file),
            output_path="tests/test_draft_evil.py",
            approved=True,
        )


@pytest.mark.integration
def test_mobilewright_ws_probe_rejects_wrong_service_and_empty_stubs_with_diagnostics(
    tmp_path: Path,
) -> None:
    from qamesh.engines.mobilewright import MobilewrightEnginePlugin

    adapter = MobilewrightEnginePlugin().qamesh_register_engines()[0]
    ctx = EngineContext(
        run_id="mob_probe_diag",
        trace_id="d" * 32,
        project_name="mob",
        environment="test",
        artifacts_dir=tmp_path / "mob_art",
    )
    adapter.setup(ctx)

    # 1. Wrong service (HTTP 404 JSON endpoint on expected WS port)
    class _HttpNotWsHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            _ = (format, args)

        def do_GET(self) -> None:
            body = b'{"status":"not-websocket"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _HttpNotWsHandler)
    port_http = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    sleep_daemon = tmp_path / "sleep_daemon.py"
    sleep_daemon.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")

    try:
        req_wrong_svc = ExecutionRequest(
            run_id="mob_probe_diag",
            trace_id="d" * 32,
            options={
                "mode": "native",
                "ws_url": f"ws://127.0.0.1:{port_http}/rpc?token=probeSecret999",
                "auto_start_daemon": True,
                "mobilecli_binary": sys.executable,
                "daemon_args": [str(sleep_daemon)],
                "rpc_timeout_seconds": 0.45,
            },
        )
        with pytest.raises(TimeoutError) as exc_info:
            adapter.execute(req_wrong_svc, ctx)
        msg = str(exc_info.value)
        assert "404" in msg
        assert "probeSecret999" not in msg
        assert "***REDACTED***" in msg
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2.0)

    # 2. Pure TCP stub accepting and immediately closing without HTTP 101 must fail readiness
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port_tcp = int(s.getsockname()[1])

    empty_close_daemon = tmp_path / "empty_close_daemon.py"
    empty_close_daemon.write_text(
        "\n".join(
            [
                "import socket, sys, time",
                "port = int(sys.argv[1])",
                "srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)",
                "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)",
                "srv.bind(('127.0.0.1', port))",
                "srv.listen(4)",
                "deadline = time.monotonic() + 5.0",
                "while time.monotonic() < deadline:",
                "    srv.settimeout(0.2)",
                "    try:",
                "        c, _ = srv.accept()",
                "        c.close()",
                "    except TimeoutError:",
                "        pass",
            ]
        ),
        encoding="utf-8",
    )
    req_empty = ExecutionRequest(
        run_id="mob_probe_diag",
        trace_id="d" * 32,
        options={
            "mode": "native",
            "ws_url": f"ws://127.0.0.1:{port_tcp}/rpc",
            "auto_start_daemon": True,
            "mobilecli_binary": sys.executable,
            "daemon_args": [str(empty_close_daemon), str(port_tcp)],
            "rpc_timeout_seconds": 0.45,
        },
    )
    with pytest.raises(TimeoutError, match="before"):
        adapter.execute(req_empty, ctx)
