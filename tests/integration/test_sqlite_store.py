"""Integration tests for SQLiteStore persistence and schema round-trips."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
)
from qamesh.core.storage import CURRENT_SCHEMA_VERSION, SQLiteStore


@pytest.mark.integration
def test_sqlite_store_migrations_and_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "qamesh.db"
    store = SQLiteStore(db_path)
    store.initialize()

    conn = sqlite3.connect(db_path)
    version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    conn.close()
    assert version == CURRENT_SCHEMA_VERSION

    run = RunRecord(run_id="run_abc", project_name="store-test", engines=["dummy"])
    store.create_run(run)

    ev = EventSchemaV1(
        run_id="run_abc",
        engine_name="dummy",
        layer=LayerType.CORE,
        suite_name="suite1",
        test_case="test_fail",
        status=EventStatus.FAILED,
        metrics={"duration_check": 1.0},
        evidence=[
            EvidenceRef(
                kind=EvidenceKind.LOG,
                path="artifacts/run_abc/log.json",
                media_type="application/json",
                description="Log artifact",
            )
        ],
        error=ExecutionError(error_type="AssertionError", message="Boom"),
        tags=["smoke"],
        metadata={"attempt": 1},
    )
    store.save_events([ev])
    store.update_run(
        run.model_copy(
            update={
                "status": RunStatus.FAILED,
                "total_events": 1,
                "failed_events": 1,
            }
        )
    )

    loaded_run = store.get_run("run_abc")
    assert loaded_run is not None
    assert loaded_run.status == RunStatus.FAILED
    assert loaded_run.failed_events == 1

    loaded_events = store.list_events("run_abc")
    assert len(loaded_events) == 1
    assert loaded_events[0].error_fingerprint == ev.error_fingerprint
    assert len(loaded_events[0].evidence) == 1
    assert loaded_events[0].evidence[0].path == "artifacts/run_abc/log.json"
    assert store.get_run("missing") is None

    # Verify cross-run trace queries
    trace_runs = store.list_runs_by_trace(run.trace_id)
    assert [r.run_id for r in trace_runs] == ["run_abc"]
    trace_events = store.list_events_by_trace(ev.trace_id)
    assert len(trace_events) == 1
    assert trace_events[0].event_id == ev.event_id
    store.close()
