"""SQLite implementation of RunStore with schema migrations and WAL mode."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunRecord,
    RunStatus,
)
from qamesh.core.storage.base import StorageError

CURRENT_SCHEMA_VERSION = 1

_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runs (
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
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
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
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS evidence (
        evidence_id TEXT PRIMARY KEY,
        event_id TEXT NOT NULL REFERENCES events(event_id) ON DELETE CASCADE,
        run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        path TEXT NOT NULL,
        media_type TEXT NOT NULL,
        sha256 TEXT,
        description TEXT,
        metadata_json TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_runs_started_at ON runs(started_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_events_run_id ON events(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_events_trace_id ON events(trace_id)",
    "CREATE INDEX IF NOT EXISTS idx_events_engine_name ON events(engine_name)",
    "CREATE INDEX IF NOT EXISTS idx_events_status ON events(status)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_event_id ON evidence(event_id)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_run_id ON evidence(run_id)",
)


class SQLiteStore:
    """SQLite-backed RunStore supporting versioned migrations and atomic writes."""

    def __init__(self, db_path: Path | str = Path(".qamesh/qamesh.db")) -> None:
        self.db_path = Path(db_path) if str(db_path) != ":memory:" else db_path
        self._conn: sqlite3.Connection | None = None

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            target = str(self.db_path)
            if target != ":memory:":
                Path(target).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(target)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if target != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            self._conn = conn
        return self._conn

    def initialize(self) -> None:
        """Create tables, indexes, and record the current migration version."""
        try:
            conn = self._connection()
            with conn:
                for stmt in _DDL_STATEMENTS:
                    conn.execute(stmt)
                row = conn.execute(
                    "SELECT version FROM schema_migrations WHERE version = ?",
                    (CURRENT_SCHEMA_VERSION,),
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                        (CURRENT_SCHEMA_VERSION, datetime.now(UTC).isoformat()),
                    )
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to initialize SQLiteStore: {exc}") from exc

    def create_run(self, run: RunRecord) -> None:
        """Insert a new RunRecord."""
        try:
            conn = self._connection()
            with conn:
                conn.execute(
                    """
                    INSERT INTO runs (
                        run_id, schema_version, project_name, environment, engines_json,
                        status, trace_id, started_at, ended_at, duration_ms,
                        total_events, passed_events, failed_events, skipped_events,
                        error_events, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run.run_id,
                        run.schema_version,
                        run.project_name,
                        run.environment,
                        json.dumps(run.engines),
                        run.status.value,
                        run.trace_id,
                        run.started_at.isoformat(),
                        run.ended_at.isoformat() if run.ended_at else None,
                        run.duration_ms,
                        run.total_events,
                        run.passed_events,
                        run.failed_events,
                        run.skipped_events,
                        run.error_events,
                        json.dumps(run.metadata),
                    ),
                )
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to create run '{run.run_id}': {exc}") from exc

    def update_run(self, run: RunRecord) -> None:
        """Update an existing RunRecord."""
        try:
            conn = self._connection()
            with conn:
                cursor = conn.execute(
                    """
                    UPDATE runs SET
                        engines_json = ?,
                        status = ?,
                        ended_at = ?,
                        duration_ms = ?,
                        total_events = ?,
                        passed_events = ?,
                        failed_events = ?,
                        skipped_events = ?,
                        error_events = ?,
                        metadata_json = ?
                    WHERE run_id = ?
                    """,
                    (
                        json.dumps(run.engines),
                        run.status.value,
                        run.ended_at.isoformat() if run.ended_at else None,
                        run.duration_ms,
                        run.total_events,
                        run.passed_events,
                        run.failed_events,
                        run.skipped_events,
                        run.error_events,
                        json.dumps(run.metadata),
                        run.run_id,
                    ),
                )
                if cursor.rowcount == 0:
                    raise StorageError(f"Cannot update missing run '{run.run_id}'")
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to update run '{run.run_id}': {exc}") from exc

    def save_events(self, events: Sequence[EventSchemaV1]) -> None:
        """Persist a batch of EventSchemaV1 events and their EvidenceRef records."""
        if not events:
            return
        try:
            conn = self._connection()
            with conn:
                for event in events:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO events (
                            event_id, run_id, schema_version, trace_id, span_id,
                            parent_span_id, engine_name, layer, suite_name, test_case,
                            status, started_at, ended_at, duration_ms, environment,
                            device_info_json, metrics_json, error_json,
                            error_fingerprint, tags_json, metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event.event_id,
                            event.run_id,
                            event.schema_version,
                            event.trace_id,
                            event.span_id,
                            event.parent_span_id,
                            event.engine_name,
                            event.layer.value,
                            event.suite_name,
                            event.test_case,
                            event.status.value,
                            event.started_at.isoformat(),
                            event.ended_at.isoformat(),
                            event.duration_ms if event.duration_ms is not None else 0.0,
                            event.environment,
                            json.dumps(event.device_info),
                            json.dumps(event.metrics),
                            event.error.model_dump_json() if event.error else None,
                            event.error_fingerprint,
                            json.dumps(event.tags),
                            json.dumps(event.metadata),
                        ),
                    )
                    for ref in event.evidence:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO evidence (
                                evidence_id, event_id, run_id, kind, path,
                                media_type, sha256, description, metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ref.evidence_id,
                                event.event_id,
                                event.run_id,
                                ref.kind.value,
                                ref.path,
                                ref.media_type,
                                ref.sha256,
                                ref.description,
                                json.dumps(ref.metadata),
                            ),
                        )
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to persist events: {exc}") from exc

    def get_run(self, run_id: str) -> RunRecord | None:
        """Fetch a single RunRecord by run_id."""
        try:
            conn = self._connection()
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self._row_to_run(row) if row is not None else None
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to load run '{run_id}': {exc}") from exc

    def list_runs(self, limit: int = 20) -> list[RunRecord]:
        """List recent RunRecord entries ordered newest first."""
        try:
            conn = self._connection()
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_run(row) for row in rows]
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to list runs: {exc}") from exc

    def list_events(self, run_id: str) -> list[EventSchemaV1]:
        """List all persisted events and attached evidence for a run."""
        try:
            conn = self._connection()
            event_rows = conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY started_at ASC",
                (run_id,),
            ).fetchall()
            evidence_rows = conn.execute(
                "SELECT * FROM evidence WHERE run_id = ?",
                (run_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to list events for '{run_id}': {exc}") from exc

        return self._hydrate_events(event_rows, evidence_rows)

    def list_runs_by_trace(self, trace_id: str) -> list[RunRecord]:
        """List all runs sharing a W3C trace_id ordered chronologically."""
        try:
            conn = self._connection()
            rows = conn.execute(
                """
                SELECT DISTINCT r.*
                FROM runs r
                LEFT JOIN events e ON r.run_id = e.run_id
                WHERE r.trace_id = ? OR e.trace_id = ?
                ORDER BY r.started_at ASC
                """,
                (trace_id, trace_id),
            ).fetchall()
            return [self._row_to_run(row) for row in rows]
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to list runs for trace '{trace_id}': {exc}") from exc

    def list_events_by_trace(self, trace_id: str) -> list[EventSchemaV1]:
        """List all persisted events and attached evidence sharing a W3C trace_id."""
        try:
            conn = self._connection()
            event_rows = conn.execute(
                "SELECT * FROM events WHERE trace_id = ? ORDER BY started_at ASC",
                (trace_id,),
            ).fetchall()
            evidence_rows = conn.execute(
                """
                SELECT ev.*
                FROM evidence ev
                INNER JOIN events e ON ev.event_id = e.event_id
                WHERE e.trace_id = ?
                """,
                (trace_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to list events for trace '{trace_id}': {exc}") from exc

        return self._hydrate_events(event_rows, evidence_rows)

    def get_event(self, event_id: str) -> EventSchemaV1 | None:
        """Fetch a single EventSchemaV1 and its evidence by event_id."""
        try:
            conn = self._connection()
            event_row = conn.execute(
                "SELECT * FROM events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if event_row is None:
                return None
            evidence_rows = conn.execute(
                "SELECT * FROM evidence WHERE event_id = ?",
                (event_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to load event '{event_id}': {exc}") from exc

        return self._row_to_event(
            event_row,
            [self._row_to_evidence(row) for row in evidence_rows],
        )

    def get_evidence(self, evidence_id: str) -> EvidenceRef | None:
        """Fetch a single EvidenceRef by evidence_id."""
        try:
            conn = self._connection()
            row = conn.execute(
                "SELECT * FROM evidence WHERE evidence_id = ?",
                (evidence_id,),
            ).fetchone()
            return self._row_to_evidence(row) if row is not None else None
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to load evidence '{evidence_id}': {exc}") from exc

    def _hydrate_events(
        self,
        event_rows: list[sqlite3.Row],
        evidence_rows: list[sqlite3.Row],
    ) -> list[EventSchemaV1]:
        evidence_by_event: dict[str, list[EvidenceRef]] = {}
        for erow in evidence_rows:
            ev_id = str(erow["event_id"])
            evidence_by_event.setdefault(ev_id, []).append(self._row_to_evidence(erow))

        return [
            self._row_to_event(row, evidence_by_event.get(str(row["event_id"]), []))
            for row in event_rows
        ]

    def close(self) -> None:
        """Close the SQLite connection if open."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        ended_raw = row["ended_at"]
        return RunRecord(
            schema_version="1.0.0",
            run_id=str(row["run_id"]),
            project_name=str(row["project_name"]),
            environment=str(row["environment"]),
            engines=cast(list[str], json.loads(str(row["engines_json"]))),
            status=RunStatus(str(row["status"])),
            trace_id=str(row["trace_id"]),
            started_at=datetime.fromisoformat(str(row["started_at"])),
            ended_at=datetime.fromisoformat(str(ended_raw)) if ended_raw else None,
            duration_ms=float(row["duration_ms"]) if row["duration_ms"] is not None else None,
            total_events=int(row["total_events"]),
            passed_events=int(row["passed_events"]),
            failed_events=int(row["failed_events"]),
            skipped_events=int(row["skipped_events"]),
            error_events=int(row["error_events"]),
            metadata=cast(dict[str, Any], json.loads(str(row["metadata_json"]))),
        )

    @staticmethod
    def _row_to_evidence(row: sqlite3.Row) -> EvidenceRef:
        return EvidenceRef(
            evidence_id=str(row["evidence_id"]),
            kind=EvidenceKind(str(row["kind"])),
            path=str(row["path"]),
            media_type=str(row["media_type"]),
            sha256=str(row["sha256"]) if row["sha256"] else None,
            description=str(row["description"]) if row["description"] else None,
            metadata=cast(dict[str, Any], json.loads(str(row["metadata_json"]))),
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row, evidence: list[EvidenceRef]) -> EventSchemaV1:
        raw_error = row["error_json"]
        error_obj = ExecutionError.model_validate_json(str(raw_error)) if raw_error else None
        return EventSchemaV1(
            schema_version="1.0.0",
            event_id=str(row["event_id"]),
            run_id=str(row["run_id"]),
            trace_id=str(row["trace_id"]),
            span_id=str(row["span_id"]),
            parent_span_id=str(row["parent_span_id"]) if row["parent_span_id"] else None,
            engine_name=str(row["engine_name"]),
            layer=LayerType(str(row["layer"])),
            suite_name=str(row["suite_name"]),
            test_case=str(row["test_case"]),
            status=EventStatus(str(row["status"])),
            started_at=datetime.fromisoformat(str(row["started_at"])),
            ended_at=datetime.fromisoformat(str(row["ended_at"])),
            duration_ms=float(row["duration_ms"]),
            environment=str(row["environment"]),
            device_info=cast(dict[str, Any], json.loads(str(row["device_info_json"]))),
            metrics=cast(dict[str, float], json.loads(str(row["metrics_json"]))),
            evidence=evidence,
            error=error_obj,
            error_fingerprint=(str(row["error_fingerprint"]) if row["error_fingerprint"] else None),
            tags=cast(list[str], json.loads(str(row["tags_json"]))),
            metadata=cast(dict[str, Any], json.loads(str(row["metadata_json"]))),
        )
