"""Integration and resilience tests for Sprint 2 execution lifecycle, locks, and storage."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.config import (
    EngineInstanceConfig,
    ExecutionConfig,
    NotifierInstanceConfig,
    QAMeshConfig,
    StorageConfig,
)
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.contracts.notifier import NotificationPayload, NotifierMetadata
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    LayerType,
    RunRecord,
    RunStatus,
    new_span_id,
)
from qamesh.core.execution import ExecutionRunner, SessionLockError, SessionLockManager
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.plugins import PluginRegistry
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.core.reporting import build_standalone_html_from_store
from qamesh.core.reporting.reports import read_evidence_excerpt
from qamesh.core.storage import CURRENT_SCHEMA_VERSION, SQLiteStore, StorageError
from qamesh.dashboard import create_dashboard_server, export_static_bundle
from qamesh.engines.accessibility import AccessibilityEnginePlugin
from qamesh.engines.evals import EvalsEnginePlugin
from qamesh.engines.k6 import K6EnginePlugin
from qamesh.engines.mobilewright import MobilewrightEnginePlugin
from qamesh.engines.playwright import PlaywrightEnginePlugin

cli_runner = CliRunner()


def _make_config(
    tmp_path: Path,
    *,
    engines: dict[str, EngineInstanceConfig] | None = None,
    default_timeout_seconds: float = 30.0,
) -> QAMeshConfig:
    return QAMeshConfig(
        project_name="resilience-suite",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(
            artifacts_dir=tmp_path / "artifacts",
            default_timeout_seconds=default_timeout_seconds,
        ),
        engines=engines or {},
    )


class _HangingExecuteAdapter:
    def __init__(self, *, sleep_in_setup: bool = False) -> None:
        self.sleep_in_setup = sleep_in_setup
        self.teardown_called = False
        self.cancel_hook_called = False

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="hanging",
            version="0.1.0",
            layer=LayerType.CORE,
            description="Test adapter that blocks past runner deadline",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        if self.sleep_in_setup:
            time.sleep(2.0)

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        context.register_cancel_hook(lambda: setattr(self, "cancel_hook_called", True))
        context.cancel_event.wait(timeout=5.0)
        context.check_cancelled()
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        self.teardown_called = True
        context.shared_state["hanging_teardown"] = True


class _InterruptingAdapter:
    def __init__(self) -> None:
        self.teardown_called = False

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="interrupting",
            version="0.1.0",
            layer=LayerType.CORE,
            description="Test adapter that emits one event then raises KeyboardInterrupt",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        ev = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case="interrupt::partial_pass",
            status=EventStatus.PASSED,
            environment=request.environment,
        )
        context.emit(ev)
        raise KeyboardInterrupt

    def teardown(self, context: EngineContext) -> None:
        self.teardown_called = True
        context.shared_state["interrupted_teardown"] = True


class _TeardownCrashAndStreamAdapter:
    def __init__(self) -> None:
        self.validate_calls = 0
        self.validated_configs: list[dict[str, Any]] = []

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="flaky_teardown",
            version="0.1.0",
            layer=LayerType.CORE,
            description="Streams events, returns overlap, and crashes in teardown",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        self.validate_calls += 1
        self.validated_configs.append(dict(config))

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        ev1 = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case="streamed_case_1",
            status=EventStatus.PASSED,
            environment=request.environment,
        )
        ev2 = EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=new_span_id(),
            engine_name=self.metadata.name,
            layer=self.metadata.layer,
            suite_name=request.suite_name,
            test_case="returned_case_2",
            status=EventStatus.PASSED,
            environment=request.environment,
        )
        context.emit(ev1)
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[ev1, ev2],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        _ = context
        raise RuntimeError("cleanup failure with Bearer tear_secret_tok99")


class _CaptureNotifierPlugin:
    def __init__(
        self,
        payloads: list[NotificationPayload],
        failure_message: str | None = None,
    ) -> None:
        self._payloads = payloads
        self._failure_message = failure_message

    @hookimpl
    def qamesh_register_notifiers(self) -> list[Any]:
        parent = self

        class _Notifier:
            @property
            def metadata(self) -> NotifierMetadata:
                return NotifierMetadata(
                    name="capture",
                    version="0.1.0",
                    description="Test capture notifier",
                )

            def validate_config(self, config: dict[str, Any]) -> None:
                _ = config

            def notify(self, payload: NotificationPayload) -> None:
                parent._payloads.append(payload)
                if parent._failure_message is not None:
                    raise RuntimeError(parent._failure_message)

        return [_Notifier()]


@pytest.mark.integration
@pytest.mark.parametrize("sleep_in_setup", [False, True])
def test_runner_deadline_watchdog_cancels_hanging_adapter_and_runs_teardown(
    tmp_path: Path,
    sleep_in_setup: bool,
) -> None:
    adapter = _HangingExecuteAdapter(sleep_in_setup=sleep_in_setup)
    registry = PluginRegistry()

    class _Plugin:
        @hookimpl
        def qamesh_register_engines(self) -> list[EngineAdapter]:
            return [adapter]

    registry.register_plugin(_Plugin(), name="hanging_plugin")
    cfg = _make_config(tmp_path)
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=registry, store=store)

    try:
        t0 = time.monotonic()
        run, events = runner.run(engines=["hanging"], timeout_seconds=0.3)
        elapsed = time.monotonic() - t0
    finally:
        store.close()

    assert elapsed < 4.0
    assert adapter.teardown_called is True
    assert run.status == RunStatus.ERROR
    assert any(
        ev.status == EventStatus.ERROR and ev.error and "Timeout" in ev.error.error_type
        for ev in events
    )
    if not sleep_in_setup:
        assert adapter.cancel_hook_called is True


@pytest.mark.integration
def test_subprocess_timeouts_kill_children_preserve_partial_events_and_redact(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    store = SQLiteStore(cfg.storage.sqlite_path)
    registry = PluginRegistry()
    registry.register_plugin(K6EnginePlugin(), name="k6")
    registry.register_plugin(AccessibilityEnginePlugin(), name="accessibility")
    registry.register_plugin(EvalsEnginePlugin(), name="evals")
    registry.register_plugin(MobilewrightEnginePlugin(), name="mobile")
    runner = ExecutionRunner(config=cfg, registry=registry, store=store)

    k6_helper = tmp_path / "k6_helper.py"
    k6_helper.write_text(
        "\n".join(
            [
                "from pathlib import Path",
                "import json, sys, time",
                "mode = Path(sys.argv[1]).read_text(encoding='utf-8').strip()",
                "out = sys.argv[2]",
                "if mode == 'fast':",
                "    m = {'http_req_duration': {'avg': 12.0, 'p(95)': 20.0}}",
                "    with open(out, 'w', encoding='utf-8') as f:",
                "        json.dump({'metrics': m}, f)",
                "    sys.exit(0)",
                "sys.stderr.write('Authorization: Bearer k6-leak-secret-123\\n')",
                "sys.stderr.flush()",
                "time.sleep(10)",
            ]
        ),
        encoding="utf-8",
    )

    pa11y_helper = tmp_path / "pa11y_helper.py"
    pa11y_helper.write_text(
        "\n".join(
            [
                "import sys, time",
                "url = sys.argv[1]",
                "if 'fast' in url:",
                "    print('[]')",
                "    sys.exit(0)",
                "sys.stderr.write('api_key=pa11y_secret_987\\n')",
                "sys.stderr.flush()",
                "time.sleep(10)",
            ]
        ),
        encoding="utf-8",
    )

    sleep_helper = tmp_path / "sleep_helper.py"
    sleep_helper.write_text(
        "\n".join(
            [
                "import sys, time",
                "sys.stderr.write('auth_token=subprocess_secret_456\\n')",
                "sys.stderr.flush()",
                "time.sleep(10)",
            ]
        ),
        encoding="utf-8",
    )

    try:
        k6_run, k6_events = runner.run(
            engines=["k6"],
            timeout_seconds=2.5,
            engine_options_override={
                "k6": {
                    "k6_command": [sys.executable, str(k6_helper), "{script}", "{summary}"],
                    "capture_timeseries": False,
                    "profiles": [
                        {"name": "fast_profile", "inline_script": "fast"},
                        {"name": "slow_profile", "inline_script": "slow"},
                    ],
                }
            },
        )
        assert len(k6_events) == 2
        assert k6_events[0].test_case == "fast_profile"
        assert k6_events[0].status == EventStatus.PASSED
        assert k6_events[1].test_case == "slow_profile"
        assert k6_events[1].status == EventStatus.ERROR
        assert k6_events[1].error is not None
        assert k6_events[1].error.error_type == "TimeoutExpired"
        assert k6_run.status == RunStatus.ERROR
        k6_log = Path(k6_events[1].evidence[0].path).read_text(encoding="utf-8")
        assert "k6-leak-secret-123" not in k6_log
        assert "***REDACTED***" in k6_log

        a11y_run, a11y_events = runner.run(
            engines=["accessibility"],
            timeout_seconds=2.5,
            engine_options_override={
                "accessibility": {
                    "mode": "pa11y",
                    "pa11y_command": [sys.executable, str(pa11y_helper), "{url}"],
                    "targets": [
                        {"name": "fast_page", "url": "http://127.0.0.1/fast"},
                        {"name": "slow_page", "url": "http://127.0.0.1/slow"},
                    ],
                }
            },
        )
        assert len(a11y_events) == 2
        assert a11y_events[0].status == EventStatus.PASSED
        assert a11y_events[1].status == EventStatus.ERROR
        assert a11y_run.status == RunStatus.ERROR
        pa11y_log = Path(a11y_events[1].evidence[0].path).read_text(encoding="utf-8")
        assert "pa11y_secret_987" not in pa11y_log

        evals_run, evals_events = runner.run(
            engines=["evals"],
            timeout_seconds=1.2,
            engine_options_override={
                "evals": {
                    "promptfoo_command": [sys.executable, str(sleep_helper), "{output}"],
                    "cases": [
                        {
                            "name": "det_case",
                            "prompt": "Say hello",
                            "actual_output": "Hello world",
                            "expected_output": "Hello world",
                        }
                    ],
                }
            },
        )
        assert evals_run.status == RunStatus.ERROR
        assert any(
            ev.test_case == "det_case" and ev.status == EventStatus.PASSED for ev in evals_events
        )
        pf_timeout = next(ev for ev in evals_events if ev.test_case == "promptfoo::timeout")
        assert pf_timeout.status == EventStatus.ERROR
        pf_log_path = Path(pf_timeout.evidence[0].path)
        assert (
            evals_run.run_id
            not in pf_log_path.relative_to(
                cfg.execution.artifacts_dir / evals_run.run_id / "evals"
            ).parts
        )
        assert "subprocess_secret_456" not in pf_log_path.read_text(encoding="utf-8")

        mob_run, mob_events = runner.run(
            engines=["mobile"],
            timeout_seconds=1.2,
            engine_options_override={
                "mobile": {
                    "mode": "ts_bridge",
                    "ts_command": [sys.executable, str(sleep_helper)],
                }
            },
        )
        assert mob_run.status == RunStatus.ERROR
        assert len(mob_events) == 1
        assert mob_events[0].status == EventStatus.ERROR
        assert mob_events[0].error is not None
        assert mob_events[0].error.error_type == "TimeoutExpired"
        assert "subprocess_secret_456" not in Path(mob_events[0].evidence[0].path).read_text(
            encoding="utf-8"
        )
    finally:
        store.close()


@pytest.mark.integration
def test_keyboard_interrupt_persists_interrupted_run_and_cli_exits_130(
    tmp_path: Path,
) -> None:
    adapter = _InterruptingAdapter()
    payloads: list[NotificationPayload] = []
    registry = PluginRegistry()

    class _EngPlugin:
        @hookimpl
        def qamesh_register_engines(self) -> list[EngineAdapter]:
            return [adapter]

    registry.register_plugin(_EngPlugin(), name="int_engine")
    registry.register_plugin(_CaptureNotifierPlugin(payloads), name="capture_notif")

    cfg = QAMeshConfig(
        project_name="interrupt-suite",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
        notifiers={"capture": {"enabled": True, "options": {}}},  # type: ignore[arg-type]
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=registry, store=store)

    try:
        with pytest.raises(KeyboardInterrupt):
            runner.run(engines=["interrupting"])

        assert adapter.teardown_called is True
        runs = store.list_runs(limit=5)
        assert len(runs) == 1
        saved = runs[0]
        assert saved.status == RunStatus.INTERRUPTED
        assert saved.ended_at is not None
        assert saved.total_events == 2
        assert saved.passed_events == 1
        assert saved.error_events == 1
        assert len(store.list_events(saved.run_id)) == 2
        assert len(payloads) == 1
        assert payloads[0].run.status == RunStatus.INTERRUPTED
        assert saved.metadata["notification_deliveries"][0]["status"] == "sent"
    finally:
        store.close()


@pytest.mark.integration
def test_notifier_delivery_outcomes_are_persisted_and_redacted(tmp_path: Path) -> None:
    from qamesh.engines.dummy import DummyEngineAdapter

    payloads: list[NotificationPayload] = []
    registry = PluginRegistry()
    registry.register_engine(DummyEngineAdapter())
    registry.register_plugin(
        _CaptureNotifierPlugin(payloads, "Notifier rejected Bearer notification_secret_98765"),
        name="capture_notif",
    )
    cfg = _make_config(
        tmp_path,
        engines={"dummy": EngineInstanceConfig(enabled=True, options={})},
    ).model_copy(
        update={
            "notifiers": {
                "capture": NotifierInstanceConfig(enabled=True, options={}),
            }
        }
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=registry, store=store)

    try:
        run, _ = runner.run(engines=["dummy"])
        persisted = store.get_run(run.run_id)
        assert persisted is not None
        delivery = run.metadata["notification_deliveries"][0]
        assert delivery["notifier"] == "capture"
        assert delivery["status"] == "failed"
        assert "notification_secret_98765" not in str(delivery)
        assert (
            persisted.metadata["notification_deliveries"] == run.metadata["notification_deliveries"]
        )
        assert run.status == RunStatus.PASSED
        assert len(payloads) == 1
    finally:
        store.close()

    cfg_path = tmp_path / "cli_interrupt.yaml"
    cfg_path.write_text(
        f"""
version: "1"
project_name: cli-interrupt
storage:
  sqlite_path: "{(tmp_path / "cli.db").as_posix()}"
execution:
  artifacts_dir: "{(tmp_path / "cli-art").as_posix()}"
engines:
  dummy:
    enabled: true
""",
        encoding="utf-8",
    )
    with patch("qamesh.cli.app.ExecutionRunner.run", side_effect=KeyboardInterrupt):
        res = cli_runner.invoke(app, ["run", "--config", str(cfg_path), "--timeout", "1.5"])
    assert res.exit_code == 130


@pytest.mark.integration
def test_sqlite_v2_migration_recover_stale_runs_thread_safety_and_dedup(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(db_path)
    with conn:
        conn.executescript(
            """
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
            INSERT INTO schema_migrations VALUES (1, '2026-01-01T00:00:00+00:00');
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY,
                schema_version TEXT NOT NULL,
                project_name TEXT NOT NULL,
                environment TEXT NOT NULL,
                engines_json TEXT NOT NULL,
                status TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_ms REAL,
                total_events INTEGER NOT NULL,
                passed_events INTEGER NOT NULL,
                failed_events INTEGER NOT NULL,
                skipped_events INTEGER NOT NULL,
                error_events INTEGER NOT NULL,
                metadata_json TEXT NOT NULL
            );
            CREATE TABLE events (
                event_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                schema_version TEXT NOT NULL,
                trace_id TEXT NOT NULL,
                span_id TEXT NOT NULL,
                parent_span_id TEXT,
                engine_name TEXT NOT NULL,
                layer TEXT NOT NULL,
                suite_name TEXT NOT NULL,
                test_case TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                duration_ms REAL NOT NULL,
                environment TEXT NOT NULL,
                device_info_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                error_json TEXT,
                error_fingerprint TEXT,
                tags_json TEXT NOT NULL,
                metadata_json TEXT NOT NULL
            );
            CREATE TABLE evidence (
                evidence_id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
                run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                path TEXT NOT NULL,
                media_type TEXT NOT NULL,
                sha256 TEXT,
                description TEXT,
                metadata_json TEXT NOT NULL
            );
            """
        )
    conn.close()

    store = SQLiteStore(db_path)
    store.initialize()
    try:
        raw_conn = sqlite3.connect(db_path)
        max_ver = raw_conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        indexes = {
            row[0]
            for row in raw_conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        raw_conn.close()
        assert max_ver == CURRENT_SCHEMA_VERSION == 5
        assert {
            "idx_events_suite_name",
            "idx_events_test_case",
            "idx_events_test_id",
            "idx_events_owner",
            "idx_events_priority",
            "idx_events_module",
            "idx_events_feature",
        }.issubset(indexes)
        assert {"idx_events_error_fingerprint", "idx_runs_status"}.issubset(indexes)

        dead_run = RunRecord(
            run_id="run_dead_pid",
            project_name="test",
            status=RunStatus.RUNNING,
            metadata={"pid": 999999},
        )
        expired_run = RunRecord(
            run_id="run_expired_deadline",
            project_name="test",
            status=RunStatus.RUNNING,
            metadata={
                "pid": os.getpid(),
                "deadline_at": (datetime.now(UTC) - timedelta(seconds=30)).isoformat(),
            },
        )
        live_run = RunRecord(
            run_id="run_live_pid",
            project_name="test",
            status=RunStatus.RUNNING,
            metadata={
                "pid": os.getpid(),
                "deadline_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            },
        )
        store.create_run(dead_run)
        store.create_run(expired_run)
        store.create_run(live_run)

        ev = EventSchemaV1(
            event_id="ev_dead_1",
            run_id=dead_run.run_id,
            engine_name="dummy",
            layer=LayerType.CORE,
            suite_name="default",
            test_case="partial",
            status=EventStatus.PASSED,
        )
        store.save_events([ev])
        with pytest.raises(StorageError):
            store.save_events([ev])

        ev_updated = ev.model_copy(update={"status": EventStatus.FAILED})
        store.save_events([ev_updated], upsert=True)
        assert store.get_event("ev_dead_1") is not None

        def _save_worker(idx: int) -> None:
            worker_ev = EventSchemaV1(
                run_id=live_run.run_id,
                engine_name="dummy",
                layer=LayerType.CORE,
                suite_name="concurrent",
                test_case=f"thread_{idx}",
                status=EventStatus.PASSED,
            )
            store.save_events([worker_ev])

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(_save_worker, range(12)))
        assert len(store.list_events(live_run.run_id)) == 12

        recovered = store.recover_stale_runs()
        recovered_ids = {r.run_id for r in recovered}
        assert recovered_ids == {"run_dead_pid", "run_expired_deadline"}
        dead_loaded = store.get_run("run_dead_pid")
        live_loaded = store.get_run("run_live_pid")
        assert dead_loaded is not None and dead_loaded.status == RunStatus.INTERRUPTED
        assert dead_loaded.total_events == 1
        assert dead_loaded.metadata.get("recovered") is True
        assert live_loaded is not None and live_loaded.status == RunStatus.RUNNING
    finally:
        store.close()

    cfg_path = tmp_path / "recover.yaml"
    cfg_path.write_text(
        f"""
version: "1"
project_name: recover-cli
storage:
  sqlite_path: "{db_path.as_posix()}"
execution:
  artifacts_dir: "{(tmp_path / "art").as_posix()}"
""",
        encoding="utf-8",
    )
    store2 = SQLiteStore(db_path)
    store2.initialize()
    store2.create_run(
        RunRecord(
            run_id="run_cli_dead",
            project_name="test",
            status=RunStatus.RUNNING,
            metadata={"pid": 999998},
        )
    )
    store2.close()
    rec_res = cli_runner.invoke(app, ["runs", "recover", "--config", str(cfg_path), "--json"])
    assert rec_res.exit_code == 0
    rec_payload = json.loads(rec_res.stdout)
    assert isinstance(rec_payload, list)
    assert len(rec_payload) == 1
    assert rec_payload[0]["run_id"] == "run_cli_dead"
    assert rec_payload[0]["status"] == "interrupted"


@pytest.mark.integration
def test_teardown_error_reconciliation_and_deep_merge_options(tmp_path: Path) -> None:
    adapter = _TeardownCrashAndStreamAdapter()
    registry = PluginRegistry()

    class _Plugin:
        @hookimpl
        def qamesh_register_engines(self) -> list[EngineAdapter]:
            return [adapter]

    registry.register_plugin(_Plugin(), name="teardown_crash")
    cfg = _make_config(
        tmp_path,
        engines={
            "flaky_teardown": EngineInstanceConfig(
                enabled=True,
                options={"headers": {"X-Base": "keep", "X-Override": "old"}, "flag": True},
            )
        },
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=registry, store=store)
    try:
        run, events = runner.run(
            engines=["flaky_teardown"],
            engine_options_override={"flaky_teardown": {"headers": {"X-Override": "new"}}},
        )
        assert adapter.validate_calls == 1
        assert adapter.validated_configs[0] == {
            "headers": {"X-Base": "keep", "X-Override": "new"},
            "flag": True,
        }
        assert run.status == RunStatus.ERROR
        assert run.total_events == 3
        assert len(events) == 3
        assert len(store.list_events(run.run_id)) == 3
        teardown_ev = next(ev for ev in events if ev.test_case == "flaky_teardown::teardown")
        assert teardown_ev.status == EventStatus.ERROR
        assert teardown_ev.error is not None
        assert "tear_secret_tok99" not in teardown_ev.error.message
        assert "***REDACTED***" in teardown_ev.error.message
    finally:
        store.close()


@pytest.mark.integration
def test_evidence_sha256_integrity_mismatch_detected_everywhere(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    artifacts = cfg.execution.artifacts_dir
    artifacts.mkdir(parents=True, exist_ok=True)
    log_file = artifacts / "sample.log"
    log_file.write_text("original verified payload\n", encoding="utf-8")
    good_sha = compute_file_sha256(log_file)

    store = SQLiteStore(cfg.storage.sqlite_path)
    store.initialize()
    try:
        run = RunRecord(
            run_id="run_tamper",
            project_name="tamper-check",
            engines=["dummy"],
            status=RunStatus.PASSED,
            total_events=1,
            passed_events=1,
        )
        store.create_run(run)
        ref = EvidenceRef(
            evidence_id="evid_tamper_1",
            kind=EvidenceKind.LOG,
            path=str(log_file),
            media_type="text/plain",
            sha256=good_sha,
        )
        ev = EventSchemaV1(
            run_id=run.run_id,
            engine_name="dummy",
            layer=LayerType.CORE,
            suite_name="default",
            test_case="integrity_case",
            status=EventStatus.PASSED,
            evidence=[ref],
        )
        store.save_events([ev])

        log_file.write_text("TAMPERED CONTENT\n", encoding="utf-8")

        excerpt = read_evidence_excerpt(ref)
        assert excerpt.integrity_verified is False
        assert excerpt.excerpt is not None
        assert "INTEGRITY MISMATCH" in excerpt.excerpt

        html_out = build_standalone_html_from_store(store, run_id=run.run_id)
        assert "INTEGRITY MISMATCH" in html_out
        assert "TAMPERED CONTENT" not in html_out

        registry = PluginRegistry()
        bundle_info = export_static_bundle(
            cfg,
            store,
            registry,
            output_dir=tmp_path / "bundle",
            root_dir=tmp_path,
        )
        run_bundle_json = json.loads(
            (tmp_path / "bundle" / "data" / "runs" / f"{run.run_id}.json").read_text(
                encoding="utf-8"
            )
        )
        assert bundle_info["runs_exported"] >= 1
        tampered_excerpt = run_bundle_json["evidence_excerpts"]["evid_tamper_1"]
        assert tampered_excerpt["integrity_verified"] is False
        assert "INTEGRITY MISMATCH" in tampered_excerpt["excerpt"]
        assert not list((tmp_path / "bundle" / "artifacts").glob("*"))

        server = create_dashboard_server(
            cfg,
            host="127.0.0.1",
            port=0,
            root_dir=tmp_path,
            registry=registry,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            resp = httpx.get(f"{server.url}/api/evidence/evid_tamper_1", timeout=5.0)
            assert resp.status_code == HTTPStatus.CONFLICT
        finally:
            server.shutdown()
    finally:
        store.close()


@pytest.mark.integration
def test_cross_process_session_locks_and_shared_storage_state_lock(tmp_path: Path) -> None:
    lock_dir = tmp_path / "locks"
    mgr = SessionLockManager(lock_dir=lock_dir)
    ready_file = tmp_path / "holder_ready.txt"
    release_file = tmp_path / "holder_release.txt"
    holder_script = tmp_path / "lock_holder.py"
    holder_script.write_text(
        "\n".join(
            [
                "import time, sys",
                "from pathlib import Path",
                "from qamesh.core.execution.locks import SessionLockManager",
                "lock_dir, ready, rel = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])",
                "m = SessionLockManager(lock_dir=lock_dir)",
                "m.acquire('shared_res', 'child_owner')",
                "ready.write_text('locked', encoding='utf-8')",
                "deadline = time.monotonic() + 10.0",
                "while not rel.exists() and time.monotonic() < deadline:",
                "    time.sleep(0.05)",
            ]
        ),
        encoding="utf-8",
    )

    child = subprocess.Popen(
        [sys.executable, str(holder_script), str(lock_dir), str(ready_file), str(release_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        wait_until = time.monotonic() + 10.0
        while not ready_file.exists() and time.monotonic() < wait_until:
            assert child.poll() is None, (
                f"Holder failed: {child.stderr.read() if child.stderr else ''}"
            )
            time.sleep(0.05)
        assert ready_file.exists()

        with pytest.raises(SessionLockError):
            mgr.acquire("shared_res", "parent_owner")
    finally:
        release_file.write_text("go", encoding="utf-8")
        child.wait(timeout=5.0)

    # Child exited without releasing; stale dead-PID lock file must be automatically reclaimed.
    mgr.acquire("shared_res", "parent_owner")
    assert mgr.current_owner("shared_res") == "parent_owner"
    mgr.release("shared_res", "parent_owner")

    shared_state = tmp_path / "auth.json"
    shared_state.write_text("{}", encoding="utf-8")
    pw_adapter = PlaywrightEnginePlugin().qamesh_register_engines()[0]
    a11y_adapter = AccessibilityEnginePlugin().qamesh_register_engines()[0]
    pw_ctx = EngineContext(
        run_id="r1",
        trace_id="a" * 32,
        project_name="p",
        environment="test",
        artifacts_dir=tmp_path / "art1",
        session_locks=mgr,
    )
    a11y_ctx = EngineContext(
        run_id="r2",
        trace_id="b" * 32,
        project_name="p",
        environment="test",
        artifacts_dir=tmp_path / "art2",
        session_locks=mgr,
    )
    pw_adapter.setup(pw_ctx)
    a11y_adapter.setup(a11y_ctx)

    entered_pw = threading.Event()
    release_pw = threading.Event()

    def _slow_pw(*args: Any, **kwargs: Any) -> EngineResult:
        _ = (args, kwargs)
        entered_pw.set()
        release_pw.wait(timeout=5.0)
        return EngineResult(
            engine_name="playwright", status=RunStatus.PASSED, events=[], exit_code=0
        )

    with patch.object(
        type(pw_adapter),
        "_execute_native_scenarios",
        side_effect=_slow_pw,
    ):
        pw_req = ExecutionRequest(
            run_id="r1",
            trace_id="a" * 32,
            options={
                "mode": "native",
                "storage_state_path": str(shared_state),
                "scenarios": [{"name": "s1", "url": "http://127.0.0.1"}],
            },
        )
        t = threading.Thread(target=pw_adapter.execute, args=(pw_req, pw_ctx))
        t.start()
        assert entered_pw.wait(timeout=5.0)
        a11y_req = ExecutionRequest(
            run_id="r2",
            trace_id="b" * 32,
            options={
                "mode": "playwright_axe",
                "storage_state_path": str(shared_state),
                "targets": [{"name": "t1", "url": "http://127.0.0.1"}],
            },
        )
        try:
            with pytest.raises(SessionLockError):
                a11y_adapter.execute(a11y_req, a11y_ctx)
        finally:
            release_pw.set()
            t.join(timeout=5.0)


@pytest.mark.integration
def test_mobilewright_auto_start_daemon_readiness_and_crash_log(tmp_path: Path) -> None:
    import socket

    adapter = MobilewrightEnginePlugin().qamesh_register_engines()[0]
    ctx = EngineContext(
        run_id="mob_daemon_run",
        trace_id="c" * 32,
        project_name="mob",
        environment="test",
        artifacts_dir=tmp_path / "mob_art",
    )
    adapter.setup(ctx)

    bad_daemon = tmp_path / "bad_daemon.py"
    bad_daemon.write_text(
        "\n".join(
            [
                "import sys",
                "sys.stderr.write('daemon fatal secret auth_token=tok_secret_999\\n')",
                "sys.stderr.flush()",
                "sys.exit(1)",
            ]
        ),
        encoding="utf-8",
    )
    bad_req = ExecutionRequest(
        run_id="mob_daemon_run",
        trace_id="c" * 32,
        options={
            "mode": "native",
            "ws_url": "ws://127.0.0.1:59991",
            "auto_start_daemon": True,
            "mobilecli_binary": sys.executable,
            "daemon_args": [str(bad_daemon)],
            "rpc_timeout_seconds": 3.0,
        },
    )
    with pytest.raises(RuntimeError, match="exited prematurely"):
        adapter.execute(bad_req, ctx)

    daemon_log = ctx.artifacts_dir / "mobilecli-daemon.log"
    assert daemon_log.is_file()
    log_text = daemon_log.read_text(encoding="utf-8")
    assert "tok_secret_999" not in log_text
    assert "***REDACTED***" in log_text

    # Pick an ephemeral localhost port for delayed TCP readiness test.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])

    good_daemon = tmp_path / "good_daemon.py"
    good_daemon.write_text(
        "\n".join(
            [
                "import base64, hashlib, socket, sys, time",
                "port = int(sys.argv[1])",
                "GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'",
                "time.sleep(0.15)",
                "srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)",
                "srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)",
                "srv.bind(('127.0.0.1', port))",
                "srv.listen(4)",
                "print('daemon listening', flush=True)",
                "deadline = time.monotonic() + 10.0",
                "while time.monotonic() < deadline:",
                "    srv.settimeout(0.2)",
                "    try:",
                "        c, _ = srv.accept()",
                "        try:",
                "            raw = c.recv(4096).decode('latin-1', errors='replace')",
                "            key = ''",
                "            for line in raw.split('\\r\\n'):",
                "                if line.lower().startswith('sec-websocket-key:'):",
                "                    key = line.split(':', 1)[1].strip()",
                "                    break",
                "            if key:",
                "                accept = base64.b64encode(",
                "                    hashlib.sha1((key + GUID).encode('ascii')).digest()",
                "                ).decode('ascii')",
                "                resp = (",
                "                    'HTTP/1.1 101 Switching Protocols\\r\\n'",
                "                    'Upgrade: websocket\\r\\n'",
                "                    'Connection: Upgrade\\r\\n'",
                "                    f'Sec-WebSocket-Accept: {accept}\\r\\n\\r\\n'",
                "                )",
                "                c.sendall(resp.encode('latin-1'))",
                "        finally:",
                "            c.close()",
                "    except TimeoutError:",
                "        pass",
            ]
        ),
        encoding="utf-8",
    )

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.list_devices.return_value = [{"id": "emulator-5554", "platform": "android"}]

    good_req = ExecutionRequest(
        run_id="mob_daemon_run",
        trace_id="c" * 32,
        options={
            "mode": "native",
            "ws_url": f"ws://127.0.0.1:{port}",
            "auto_start_daemon": True,
            "mobilecli_binary": sys.executable,
            "daemon_args": [str(good_daemon), str(port)],
            "rpc_timeout_seconds": 5.0,
        },
    )
    with patch("qamesh.engines.mobilewright.adapter.MobileCLIRPCClient", return_value=mock_client):
        res = adapter.execute(good_req, ctx)
    assert res.status == RunStatus.PASSED
    assert len(res.events) == 1
    assert "daemon listening" in (ctx.artifacts_dir / "mobilecli-daemon.log").read_text(
        encoding="utf-8"
    )


@pytest.mark.integration
def test_native_adapter_remaining_timeout_and_cli_timeout_clamp(tmp_path: Path) -> None:
    from qamesh.engines.api import ApiEnginePlugin
    from qamesh.engines.explore import ExplorationEnginePlugin

    # 1. CLI --timeout clamps against ExecutionPolicy max_timeout_seconds (1800s)
    cfg_path = tmp_path / "timeout_cli.yaml"
    cfg_path.write_text(
        f"""
version: "1"
project_name: timeout-clamp
storage:
  sqlite_path: "{(tmp_path / "clamp.db").as_posix()}"
execution:
  artifacts_dir: "{(tmp_path / "clamp-art").as_posix()}"
engines:
  dummy:
    enabled: true
""",
        encoding="utf-8",
    )
    cli_res = cli_runner.invoke(
        app, ["run", "--config", str(cfg_path), "--timeout", "9999", "--json"]
    )
    assert cli_res.exit_code == 0
    cli_payload = json.loads(cli_res.stdout)
    assert cli_payload["run"]["metadata"]["timeout_seconds"] == 1800.0

    # 2. ApiEngineAdapter respects remaining_timeout deadline across request loop
    api_adapter = ApiEnginePlugin().qamesh_register_engines()[0]
    api_ctx = EngineContext(
        run_id="api_deadline",
        trace_id="d" * 32,
        project_name="api",
        environment="test",
        artifacts_dir=tmp_path / "api_art",
        deadline_monotonic=time.monotonic() - 0.1,
    )
    api_adapter.setup(api_ctx)
    with pytest.raises(TimeoutError):
        api_adapter.execute(
            ExecutionRequest(
                run_id="api_deadline",
                trace_id="d" * 32,
                options={
                    "mode": "httpx",
                    "requests": [
                        {"name": "health", "method": "GET", "url": "http://127.0.0.1:9/health"}
                    ],
                },
            ),
            api_ctx,
        )

    # 3. ExplorationEngineAdapter cancels multi-worker pool when deadline expires
    explore_adapter = ExplorationEnginePlugin().qamesh_register_engines()[0]
    exp_ctx = EngineContext(
        run_id="exp_deadline",
        trace_id="e" * 32,
        project_name="exp",
        environment="test",
        artifacts_dir=tmp_path / "exp_art",
        deadline_monotonic=time.monotonic() + 0.25,
    )
    explore_adapter.setup(exp_ctx)

    def _slow_mobile_explore(*args: Any, **kwargs: Any) -> Any:
        _ = (args, kwargs)
        time.sleep(2.0)
        raise AssertionError("Should have timed out before returning")

    with (
        patch(
            "qamesh.engines.explore.adapter.run_mobile_persona_exploration",
            side_effect=_slow_mobile_explore,
        ),
        pytest.raises(TimeoutError),
    ):
        explore_adapter.execute(
            ExecutionRequest(
                run_id="exp_deadline",
                trace_id="e" * 32,
                options={
                    "mode": "mobile_swarm",
                    "mobile_ws_url": "ws://127.0.0.1:59999",
                    "max_workers": 2,
                    "personas": [{"name": "p1"}, {"name": "p2"}],
                },
            ),
            exp_ctx,
        )
