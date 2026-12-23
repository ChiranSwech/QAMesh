"""SQLite implementation of RunStore with schema migrations and WAL mode."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import socket
import sqlite3
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict, cast

from qamesh.core.events.redaction import redact_event, redact_run
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunProvenance,
    RunRecord,
    RunStatus,
)
from qamesh.core.execution.subprocess_utils import is_pid_alive
from qamesh.core.storage.base import EventPage, RunAggregateSummary, StorageError

CURRENT_SCHEMA_VERSION = 5


class _EventPageFacets(TypedDict):
    statuses: tuple[str, ...]
    tags: tuple[str, ...]
    owners: tuple[str, ...]
    priorities: tuple[str, ...]
    modules: tuple[str, ...]
    features: tuple[str, ...]
    layers: tuple[str, ...]
    engines: tuple[str, ...]
    event_id: str
    order_retries: bool
    query: str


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
        metadata_json TEXT NOT NULL,
        provenance_json TEXT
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
        metadata_json TEXT NOT NULL,
        test_id TEXT,
        retry_attempt INTEGER,
        dimensions_json TEXT NOT NULL DEFAULT '{}'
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
    "CREATE INDEX IF NOT EXISTS idx_events_run_started_event "
    "ON events(run_id, started_at, event_id)",
    "CREATE INDEX IF NOT EXISTS idx_events_trace_id ON events(trace_id)",
    "CREATE INDEX IF NOT EXISTS idx_events_engine_name ON events(engine_name)",
    "CREATE INDEX IF NOT EXISTS idx_events_status ON events(status)",
    "CREATE INDEX IF NOT EXISTS idx_events_error_fingerprint ON events(error_fingerprint)",
    "CREATE INDEX IF NOT EXISTS idx_events_suite_name ON events(suite_name)",
    "CREATE INDEX IF NOT EXISTS idx_events_test_case ON events(test_case)",
    "CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_event_id ON evidence(event_id)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_run_id ON evidence(run_id)",
)


class SQLiteStore:
    """Thread-safe SQLite-backed RunStore supporting migrations and atomic writes."""

    def __init__(self, db_path: Path | str = Path(".qamesh/qamesh.db")) -> None:
        self.db_path = Path(db_path) if str(db_path) != ":memory:" else db_path
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    def _connection(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                target = str(self.db_path)
                if target != ":memory:":
                    Path(target).parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(target, check_same_thread=False, timeout=15.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                conn.execute("PRAGMA busy_timeout = 15000")
                if target != ":memory:":
                    conn.execute("PRAGMA journal_mode = WAL")
                self._conn = conn
            return self._conn

    def initialize(self) -> None:
        """Create tables, indexes, and apply idempotent schema migrations."""
        with self._lock:
            try:
                conn = self._connection()
                with conn:
                    for stmt in _DDL_STATEMENTS:
                        conn.execute(stmt)
                    max_row = conn.execute(
                        "SELECT MAX(version) AS v FROM schema_migrations"
                    ).fetchone()
                    current = int(max_row["v"]) if max_row and max_row["v"] is not None else 0
                    if current < CURRENT_SCHEMA_VERSION:
                        for version in range(current + 1, CURRENT_SCHEMA_VERSION + 1):
                            if version in {3, 4}:
                                migration_columns = (
                                    (
                                        ("runs", "provenance_json", "TEXT"),
                                        ("events", "test_id", "TEXT"),
                                        ("events", "retry_attempt", "INTEGER"),
                                    )
                                    if version == 3
                                    else (
                                        (
                                            "events",
                                            "dimensions_json",
                                            "TEXT NOT NULL DEFAULT '{}'",
                                        ),
                                    )
                                )
                                for table, column, definition in migration_columns:
                                    columns = {
                                        str(row[1])
                                        for row in conn.execute(
                                            f"PRAGMA table_info({table})"
                                        ).fetchall()
                                    }
                                    if column not in columns:
                                        conn.execute(
                                            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                                        )
                            conn.execute(
                                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) "
                                "VALUES (?, ?)",
                                (version, datetime.now(UTC).isoformat()),
                            )
                    for index_sql in (
                        "CREATE INDEX IF NOT EXISTS idx_events_test_id ON events(test_id)",
                        "CREATE INDEX IF NOT EXISTS idx_events_run_started_retry_event "
                        "ON events(run_id, started_at, COALESCE(retry_attempt, "
                        "CAST(json_extract(metadata_json, '$.retry_attempt') AS INTEGER), "
                        "CAST(json_extract(metadata_json, '$.attempt') AS INTEGER), 0), event_id)",
                        "CREATE INDEX IF NOT EXISTS idx_events_owner ON events "
                        "(json_extract(dimensions_json, '$.owner'))",
                        "CREATE INDEX IF NOT EXISTS idx_events_priority ON events "
                        "(json_extract(dimensions_json, '$.priority'))",
                        "CREATE INDEX IF NOT EXISTS idx_events_module ON events "
                        "(json_extract(dimensions_json, '$.module'))",
                        "CREATE INDEX IF NOT EXISTS idx_events_feature ON events "
                        "(json_extract(dimensions_json, '$.feature'))",
                    ):
                        conn.execute(index_sql)
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to initialize SQLiteStore: {exc}") from exc

    def create_run(self, run: RunRecord) -> None:
        """Insert a new RunRecord."""
        safe_run = redact_run(run)
        with self._lock:
            try:
                conn = self._connection()
                with conn:
                    conn.execute(
                        """
                        INSERT INTO runs (
                            run_id, schema_version, project_name, environment, engines_json,
                            status, trace_id, started_at, ended_at, duration_ms,
                            total_events, passed_events, failed_events, skipped_events,
                            error_events, metadata_json, provenance_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            safe_run.run_id,
                            safe_run.schema_version,
                            safe_run.project_name,
                            safe_run.environment,
                            json.dumps(safe_run.engines),
                            safe_run.status.value,
                            safe_run.trace_id,
                            safe_run.started_at.isoformat(),
                            safe_run.ended_at.isoformat() if safe_run.ended_at else None,
                            safe_run.duration_ms,
                            safe_run.total_events,
                            safe_run.passed_events,
                            safe_run.failed_events,
                            safe_run.skipped_events,
                            safe_run.error_events,
                            json.dumps(safe_run.metadata),
                            safe_run.provenance.model_dump_json() if safe_run.provenance else None,
                        ),
                    )
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to create run '{run.run_id}': {exc}") from exc

    def update_run(self, run: RunRecord) -> None:
        """Update an existing RunRecord."""
        safe_run = redact_run(run)
        with self._lock:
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
                            metadata_json = ?,
                            provenance_json = ?
                        WHERE run_id = ?
                        """,
                        (
                            json.dumps(safe_run.engines),
                            safe_run.status.value,
                            safe_run.ended_at.isoformat() if safe_run.ended_at else None,
                            safe_run.duration_ms,
                            safe_run.total_events,
                            safe_run.passed_events,
                            safe_run.failed_events,
                            safe_run.skipped_events,
                            safe_run.error_events,
                            json.dumps(safe_run.metadata),
                            safe_run.provenance.model_dump_json() if safe_run.provenance else None,
                            safe_run.run_id,
                        ),
                    )
                    if cursor.rowcount == 0:
                        raise StorageError(f"Cannot update missing run '{run.run_id}'")
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to update run '{run.run_id}': {exc}") from exc

    def save_events(self, events: Sequence[EventSchemaV1], *, upsert: bool = False) -> None:
        """Persist EventSchemaV1/EvidenceRef rows, rejecting duplicate IDs unless upsert=True."""
        if not events:
            return
        with self._lock:
            try:
                conn = self._connection()
                event_sql = (
                    """
                    INSERT INTO events (
                        event_id, run_id, schema_version, trace_id, span_id,
                        parent_span_id, engine_name, layer, suite_name, test_case,
                        status, started_at, ended_at, duration_ms, environment,
                        device_info_json, metrics_json, error_json,
                        error_fingerprint, tags_json, metadata_json, test_id, retry_attempt,
                        dimensions_json
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    ON CONFLICT(event_id) DO UPDATE SET
                        status = excluded.status,
                        ended_at = excluded.ended_at,
                        duration_ms = excluded.duration_ms,
                        device_info_json = excluded.device_info_json,
                        metrics_json = excluded.metrics_json,
                        error_json = excluded.error_json,
                        error_fingerprint = excluded.error_fingerprint,
                        tags_json = excluded.tags_json,
                        metadata_json = excluded.metadata_json,
                        test_id = excluded.test_id,
                        retry_attempt = excluded.retry_attempt,
                        dimensions_json = excluded.dimensions_json
                    """
                    if upsert
                    else """
                    INSERT INTO events (
                        event_id, run_id, schema_version, trace_id, span_id,
                        parent_span_id, engine_name, layer, suite_name, test_case,
                        status, started_at, ended_at, duration_ms, environment,
                        device_info_json, metrics_json, error_json,
                        error_fingerprint, tags_json, metadata_json, test_id, retry_attempt,
                        dimensions_json
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """
                )
                evidence_sql = (
                    """
                    INSERT INTO evidence (
                        evidence_id, event_id, run_id, kind, path,
                        media_type, sha256, description, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(evidence_id) DO UPDATE SET
                        event_id = excluded.event_id,
                        run_id = excluded.run_id,
                        path = excluded.path,
                        media_type = excluded.media_type,
                        sha256 = excluded.sha256,
                        description = excluded.description,
                        metadata_json = excluded.metadata_json
                    """
                    if upsert
                    else """
                    INSERT INTO evidence (
                        evidence_id, event_id, run_id, kind, path,
                        media_type, sha256, description, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """
                )
                with conn:
                    for raw_event in events:
                        event = redact_event(raw_event, sanitize_paths=True)
                        if upsert:
                            keep_ids = [ref.evidence_id for ref in event.evidence]
                            if keep_ids:
                                placeholders = ",".join("?" for _ in keep_ids)
                                conn.execute(
                                    f"DELETE FROM evidence WHERE event_id = ? "
                                    f"AND evidence_id NOT IN ({placeholders})",
                                    (event.event_id, *keep_ids),
                                )
                            else:
                                conn.execute(
                                    "DELETE FROM evidence WHERE event_id = ?",
                                    (event.event_id,),
                                )
                        conn.execute(
                            event_sql,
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
                                event.test_id,
                                event.retry_attempt,
                                json.dumps(
                                    {
                                        "owner": event.owner,
                                        "priority": event.priority,
                                        "module": event.module,
                                        "feature": event.feature,
                                    }
                                ),
                            ),
                        )
                        for ref in event.evidence:
                            conn.execute(
                                evidence_sql,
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
            except sqlite3.IntegrityError as exc:
                raise StorageError(f"Duplicate event or evidence integrity error: {exc}") from exc
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to persist events: {exc}") from exc

    def recover_stale_runs(self, *, max_age_seconds: float | None = None) -> list[RunRecord]:
        """Reconcile orphaned 'running' runs whose process exited or exceeded deadline."""
        recovered: list[RunRecord] = []
        now = datetime.now(UTC)
        current_host = socket.gethostname()
        with self._lock:
            try:
                conn = self._connection()
                rows = conn.execute(
                    "SELECT * FROM runs WHERE status = ? ORDER BY started_at ASC",
                    (RunStatus.RUNNING.value,),
                ).fetchall()
                for row in rows:
                    run = self._row_to_run(row)
                    meta = dict(run.metadata)
                    pid = meta.get("pid")
                    run_host = meta.get("hostname")
                    same_host = run_host is None or run_host == current_host
                    deadline_raw = meta.get("deadline_at")
                    started_at = (
                        run.started_at
                        if run.started_at.tzinfo is not None
                        else run.started_at.replace(tzinfo=UTC)
                    )
                    age = (now - started_at).total_seconds()

                    stale = False
                    if (same_host and isinstance(pid, int) and not is_pid_alive(pid)) or (
                        max_age_seconds is not None and age >= max_age_seconds
                    ):
                        stale = True
                    elif isinstance(deadline_raw, str):
                        try:
                            parsed_deadline = datetime.fromisoformat(deadline_raw)
                            if parsed_deadline.tzinfo is None:
                                parsed_deadline = parsed_deadline.replace(tzinfo=UTC)
                            if parsed_deadline <= now:
                                stale = True
                        except ValueError:
                            pass

                    if not stale:
                        continue

                    events = self.list_events(run.run_id)
                    passed = sum(1 for ev in events if ev.status == EventStatus.PASSED)
                    failed = sum(1 for ev in events if ev.status == EventStatus.FAILED)
                    skipped = sum(1 for ev in events if ev.status == EventStatus.SKIPPED)
                    errored = sum(1 for ev in events if ev.status == EventStatus.ERROR)
                    duration_ms = round(max(0.0, age * 1000.0), 3)
                    meta["recovered"] = True
                    meta["recovered_at"] = now.isoformat()
                    updated = redact_run(
                        run.model_copy(
                            update={
                                "status": RunStatus.INTERRUPTED,
                                "ended_at": now,
                                "duration_ms": duration_ms,
                                "total_events": len(events),
                                "passed_events": passed,
                                "failed_events": failed,
                                "skipped_events": skipped,
                                "error_events": errored,
                                "metadata": meta,
                            }
                        )
                    )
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
                            WHERE run_id = ? AND status = ?
                            """,
                            (
                                json.dumps(updated.engines),
                                updated.status.value,
                                updated.ended_at.isoformat() if updated.ended_at else None,
                                updated.duration_ms,
                                updated.total_events,
                                updated.passed_events,
                                updated.failed_events,
                                updated.skipped_events,
                                updated.error_events,
                                json.dumps(updated.metadata),
                                updated.run_id,
                                RunStatus.RUNNING.value,
                            ),
                        )
                    if cursor.rowcount == 1:
                        recovered.append(updated)
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to recover stale runs: {exc}") from exc
        return recovered

    def get_run(self, run_id: str) -> RunRecord | None:
        """Fetch a single RunRecord by run_id."""
        with self._lock:
            try:
                conn = self._connection()
                row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
                return self._row_to_run(row) if row is not None else None
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to load run '{run_id}': {exc}") from exc

    def list_runs(self, limit: int = 20) -> list[RunRecord]:
        """List recent RunRecord entries ordered newest first."""
        with self._lock:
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
        with self._lock:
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

    def get_run_aggregate_summary(self, run_id: str) -> RunAggregateSummary:
        """Aggregate dashboard counts and facets in SQLite without hydrating event models."""
        with self._lock:
            try:
                conn = self._connection()
                layer_rows = conn.execute(
                    "SELECT layer, COUNT(*) AS total, "
                    "SUM(CASE WHEN status = 'passed' THEN 1 ELSE 0 END) AS passed, "
                    "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed, "
                    "SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped, "
                    "SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error, "
                    "SUM(CASE WHEN status = 'warn' THEN 1 ELSE 0 END) AS warn, "
                    "COALESCE(SUM(duration_ms), 0) AS duration_ms "
                    "FROM events WHERE run_id = ? GROUP BY layer ORDER BY layer",
                    (run_id,),
                ).fetchall()
                evidence_rows = conn.execute(
                    "SELECT kind, COUNT(*) AS count FROM evidence "
                    "WHERE run_id = ? GROUP BY kind ORDER BY kind",
                    (run_id,),
                ).fetchall()
                dimensions: dict[str, list[str]] = {}
                for json_key in ("owner", "priority", "module", "feature"):
                    rows = conn.execute(
                        "SELECT DISTINCT json_extract(dimensions_json, ?) AS value "
                        "FROM events WHERE run_id = ? AND json_extract(dimensions_json, ?) "
                        "IS NOT NULL AND json_extract(dimensions_json, ?) != '' ORDER BY value",
                        (f"$.{json_key}", run_id, f"$.{json_key}", f"$.{json_key}"),
                    ).fetchall()
                    dimensions[json_key] = [str(row[0]) for row in rows]

                tag_rows = conn.execute(
                    "SELECT DISTINCT tag.value FROM events, json_each(events.tags_json) AS tag "
                    "WHERE events.run_id = ? ORDER BY tag.value",
                    (run_id,),
                ).fetchall()
                engine_rows = conn.execute(
                    "SELECT DISTINCT engine_name FROM events WHERE run_id = ? ORDER BY engine_name",
                    (run_id,),
                ).fetchall()
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to aggregate run '{run_id}': {exc}") from exc

        evidence_by_kind = {str(row[0]): int(row[1]) for row in evidence_rows}
        return {
            "layers": [
                {
                    "layer": str(row["layer"]),
                    "total": int(row["total"]),
                    "passed": int(row["passed"]),
                    "failed": int(row["failed"]),
                    "skipped": int(row["skipped"]),
                    "error": int(row["error"]),
                    "warn": int(row["warn"]),
                    "duration_ms": float(row["duration_ms"]),
                }
                for row in layer_rows
            ],
            "evidence_count": sum(evidence_by_kind.values()),
            "evidence_by_kind": evidence_by_kind,
            "event_facets": {
                "tags": [str(row[0]) for row in tag_rows],
                "owners": dimensions["owner"],
                "priorities": dimensions["priority"],
                "modules": dimensions["module"],
                "features": dimensions["feature"],
                "layers": [str(row["layer"]) for row in layer_rows],
                "engines": [str(row[0]) for row in engine_rows],
            },
        }

    def list_events_page(
        self,
        run_id: str,
        *,
        limit: int = 100,
        cursor: str | None = None,
        statuses: Sequence[str] = (),
        tags: Sequence[str] = (),
        owners: Sequence[str] = (),
        priorities: Sequence[str] = (),
        modules: Sequence[str] = (),
        features: Sequence[str] = (),
        layers: Sequence[str] = (),
        engines: Sequence[str] = (),
        event_id: str | None = None,
        query: str | None = None,
        include_total: bool = True,
        include_evidence: bool = True,
        order_retries: bool = False,
    ) -> EventPage:
        """Fetch a bounded, stably ordered event page with server-side filters."""
        if isinstance(limit, bool) or limit < 1 or limit > 1000:
            raise ValueError("Event page limit must be between 1 and 1000")
        facets: _EventPageFacets = {
            "statuses": tuple(
                sorted({str(value).strip().lower() for value in statuses if str(value).strip()})
            ),
            "tags": tuple(sorted({str(value).strip() for value in tags if str(value).strip()})),
            "owners": tuple(sorted({str(value).strip() for value in owners if str(value).strip()})),
            "priorities": tuple(
                sorted({str(value).strip() for value in priorities if str(value).strip()})
            ),
            "modules": tuple(
                sorted({str(value).strip() for value in modules if str(value).strip()})
            ),
            "features": tuple(
                sorted({str(value).strip() for value in features if str(value).strip()})
            ),
            "layers": tuple(
                sorted({str(value).strip().lower() for value in layers if str(value).strip()})
            ),
            "engines": tuple(
                sorted({str(value).strip().lower() for value in engines if str(value).strip()})
            ),
            "event_id": (event_id or "").strip(),
            "order_retries": bool(order_retries),
            "query": (query or "").strip().casefold(),
        }
        filter_key = hashlib.sha256(
            json.dumps(facets, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        after: tuple[str, int, str] | None = None
        if cursor is not None:
            try:
                raw_decoded = json.loads(
                    base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
                )
                if not isinstance(raw_decoded, dict):
                    raise ValueError("invalid cursor fields")
                decoded = cast(dict[str, object], raw_decoded)
                started_at = decoded.get("started_at")
                event_id_value = decoded.get("event_id")
                attempt_value = decoded.get("attempt_order")
                if (
                    decoded.get("filter_key") != filter_key
                    or not isinstance(started_at, str)
                    or not isinstance(event_id_value, str)
                    or (
                        order_retries
                        and (isinstance(attempt_value, bool) or not isinstance(attempt_value, int))
                    )
                ):
                    raise ValueError("invalid cursor fields")
                if order_retries:
                    after = (
                        started_at,
                        cast(int, attempt_value),
                        event_id_value,
                    )
                else:
                    after = (started_at, 0, event_id_value)
            except (ValueError, TypeError, json.JSONDecodeError, binascii.Error) as exc:
                raise ValueError("Invalid event page cursor for these filters") from exc

        clauses = ["run_id = ?"]
        params: list[object] = [run_id]
        if facets["event_id"]:
            clauses.append("event_id = ?")
            params.append(facets["event_id"])
        status_values = tuple(value for value in facets["statuses"] if value != "missing_evidence")
        if status_values:
            clauses.append(f"status IN ({','.join('?' for _ in status_values)})")
            params.extend(status_values)
        if "missing_evidence" in facets["statuses"]:
            clauses.append(
                "status IN ('failed', 'error') AND NOT EXISTS "
                "(SELECT 1 FROM evidence WHERE evidence.event_id = events.event_id)"
            )
        for values, column_name in (
            (facets["layers"], "layer"),
            (facets["engines"], "engine_name"),
        ):
            if values:
                clauses.append(f"lower({column_name}) IN ({','.join('?' for _ in values)})")
                params.extend(values)
        if facets["tags"]:
            clauses.append(
                "EXISTS (SELECT 1 FROM json_each(events.tags_json) AS tag "
                f"WHERE tag.value IN ({','.join('?' for _ in facets['tags'])}))"
            )
            params.extend(facets["tags"])
        for values, json_key in (
            (facets["owners"], "owner"),
            (facets["priorities"], "priority"),
            (facets["modules"], "module"),
            (facets["features"], "feature"),
        ):
            if values:
                clauses.append(
                    "json_extract(dimensions_json, '$."
                    + json_key
                    + "') IN ("
                    + ",".join("?" for _ in values)
                    + ")"
                )
                params.extend(values)
        if facets["query"]:
            clauses.append(
                "(instr(lower(test_case), ?) > 0 OR instr(lower(suite_name), ?) > 0 "
                "OR instr(lower(engine_name), ?) > 0)"
            )
            params.extend((facets["query"],) * 3)
        base_where = " AND ".join(clauses)
        cursor_clause = ""
        page_params = list(params)
        if after is not None:
            cursor_time, cursor_attempt, cursor_event_id = after
            if order_retries:
                attempt_expression = (
                    "COALESCE(retry_attempt, "
                    "CAST(json_extract(metadata_json, '$.retry_attempt') AS INTEGER), "
                    "CAST(json_extract(metadata_json, '$.attempt') AS INTEGER), 0)"
                )
                cursor_clause = (
                    " AND (started_at > ? OR (started_at = ? AND "
                    f"{attempt_expression} > ?) OR (started_at = ? AND "
                    f"{attempt_expression} = ? AND event_id > ?))"
                )
                page_params.extend(
                    (
                        cursor_time,
                        cursor_time,
                        cursor_attempt,
                        cursor_time,
                        cursor_attempt,
                        cursor_event_id,
                    )
                )
            else:
                cursor_clause = " AND (started_at > ? OR (started_at = ? AND event_id > ?))"
                page_params.extend((cursor_time, cursor_time, cursor_event_id))

        with self._lock:
            try:
                conn = self._connection()
                total_count = (
                    int(
                        conn.execute(
                            f"SELECT COUNT(*) FROM events WHERE {base_where}", params
                        ).fetchone()[0]
                    )
                    if include_total
                    else 0
                )
                attempt_expression = (
                    "COALESCE(retry_attempt, "
                    "CAST(json_extract(metadata_json, '$.retry_attempt') AS INTEGER), "
                    "CAST(json_extract(metadata_json, '$.attempt') AS INTEGER), 0)"
                )
                select_columns = (
                    f"events.*, {attempt_expression} AS _attempt_order" if order_retries else "*"
                )
                ordering = (
                    f"started_at ASC, {attempt_expression} ASC, event_id ASC"
                    if order_retries
                    else "started_at ASC, event_id ASC"
                )
                rows = conn.execute(
                    f"SELECT {select_columns} FROM events WHERE "
                    + base_where
                    + cursor_clause
                    + f" ORDER BY {ordering} LIMIT ?",
                    (*page_params, limit + 1),
                ).fetchall()
                has_more = len(rows) > limit
                page_rows = rows[:limit]
                if page_rows and include_evidence:
                    event_ids = [str(row["event_id"]) for row in page_rows]
                    placeholders = ",".join("?" for _ in event_ids)
                    evidence_rows = conn.execute(
                        f"SELECT * FROM evidence WHERE event_id IN ({placeholders})",
                        event_ids,
                    ).fetchall()
                else:
                    evidence_rows = []
            except sqlite3.Error as exc:
                raise StorageError(f"Failed to page events for '{run_id}': {exc}") from exc

        events = self._hydrate_events(page_rows, evidence_rows)
        next_cursor = None
        if has_more and page_rows:
            last = page_rows[-1]
            cursor_data: dict[str, str | int] = {
                "filter_key": filter_key,
                "started_at": str(last["started_at"]),
                "event_id": str(last["event_id"]),
            }
            if order_retries:
                cursor_data["attempt_order"] = int(last["_attempt_order"])
            token = json.dumps(cursor_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
            next_cursor = base64.urlsafe_b64encode(token).decode("ascii").rstrip("=")
        return EventPage(tuple(events), next_cursor, total_count)

    def list_runs_by_trace(self, trace_id: str) -> list[RunRecord]:
        """List all runs sharing a W3C trace_id ordered chronologically."""
        with self._lock:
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
        with self._lock:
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
        with self._lock:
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
        with self._lock:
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
        with self._lock:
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
            provenance=(
                RunProvenance.model_validate_json(str(row["provenance_json"]))
                if row["provenance_json"]
                else None
            ),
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
        dimensions = (
            cast(dict[str, str | None], json.loads(str(row["dimensions_json"])))
            if row["dimensions_json"]
            else {}
        )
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
            test_id=str(row["test_id"]) if row["test_id"] else None,
            retry_attempt=int(row["retry_attempt"]) if row["retry_attempt"] is not None else None,
            owner=dimensions.get("owner"),
            priority=dimensions.get("priority"),
            module=dimensions.get("module"),
            feature=dimensions.get("feature"),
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
