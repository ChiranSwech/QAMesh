"""Validated, atomic SQLite shard merge and artifact relocation helpers."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

from qamesh.core.events import (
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
from qamesh.core.storage.base import StorageError
from qamesh.core.storage.sqlite import CURRENT_SCHEMA_VERSION, SQLiteStore

_RUN_COLUMNS = (
    "run_id",
    "schema_version",
    "project_name",
    "environment",
    "engines_json",
    "status",
    "trace_id",
    "started_at",
    "ended_at",
    "duration_ms",
    "total_events",
    "passed_events",
    "failed_events",
    "skipped_events",
    "error_events",
    "metadata_json",
    "provenance_json",
)
_EVENT_COLUMNS = (
    "event_id",
    "run_id",
    "schema_version",
    "trace_id",
    "span_id",
    "parent_span_id",
    "engine_name",
    "layer",
    "suite_name",
    "test_case",
    "status",
    "started_at",
    "ended_at",
    "duration_ms",
    "environment",
    "device_info_json",
    "metrics_json",
    "error_json",
    "error_fingerprint",
    "tags_json",
    "metadata_json",
    "test_id",
    "retry_attempt",
    "dimensions_json",
)
_EVIDENCE_COLUMNS = (
    "evidence_id",
    "event_id",
    "run_id",
    "kind",
    "path",
    "media_type",
    "sha256",
    "description",
    "metadata_json",
)
_REQUIRED_TABLES = {"schema_migrations", "runs", "events", "evidence"}


def _run_from_row(row: sqlite3.Row) -> RunRecord:
    ended = row["ended_at"]
    return RunRecord(
        schema_version=cast(Literal["1.0.0"], str(row["schema_version"])),
        run_id=str(row["run_id"]),
        project_name=str(row["project_name"]),
        environment=str(row["environment"]),
        engines=cast(list[str], json.loads(str(row["engines_json"]))),
        status=RunStatus(str(row["status"])),
        trace_id=str(row["trace_id"]),
        started_at=datetime.fromisoformat(str(row["started_at"])),
        ended_at=datetime.fromisoformat(str(ended)) if ended else None,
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


def _evidence_from_row(row: sqlite3.Row) -> EvidenceRef:
    return EvidenceRef(
        evidence_id=str(row["evidence_id"]),
        kind=EvidenceKind(str(row["kind"])),
        path=str(row["path"]),
        media_type=str(row["media_type"]),
        sha256=str(row["sha256"]) if row["sha256"] else None,
        description=str(row["description"]) if row["description"] else None,
        metadata=cast(dict[str, Any], json.loads(str(row["metadata_json"]))),
    )


def _event_from_row(row: sqlite3.Row, evidence: list[EvidenceRef]) -> EventSchemaV1:
    raw_error = row["error_json"]
    error = ExecutionError.model_validate_json(str(raw_error)) if raw_error else None
    dimensions = (
        cast(dict[str, str | None], json.loads(str(row["dimensions_json"])))
        if row["dimensions_json"]
        else {}
    )
    return EventSchemaV1(
        schema_version=cast(Literal["1.0.0"], str(row["schema_version"])),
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
        error=error,
        error_fingerprint=str(row["error_fingerprint"]) if row["error_fingerprint"] else None,
        tags=cast(list[str], json.loads(str(row["tags_json"]))),
        metadata=cast(dict[str, Any], json.loads(str(row["metadata_json"]))),
    )


def _readonly_connection(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _validate_database(
    path: Path,
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], list[sqlite3.Row]]:
    if path.is_symlink() or not path.is_file():
        raise StorageError(f"Shard database is missing or is a symlink: {path}")
    conn: sqlite3.Connection | None = None
    try:
        conn = _readonly_connection(path)
        tables = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        missing = _REQUIRED_TABLES - tables
        if missing:
            raise StorageError(
                f"Shard database has no QAMesh schema ({', '.join(sorted(missing))}): {path}"
            )
        check = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        if check.lower() != "ok":
            raise StorageError(f"Shard database integrity check failed ({check}): {path}")
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise StorageError(f"Shard database contains broken foreign keys: {path}")
        version_row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        if version_row is None or int(version_row[0] or 0) != CURRENT_SCHEMA_VERSION:
            raise StorageError(f"Shard database schema version is unsupported: {path}")
        for table, expected in (
            ("runs", _RUN_COLUMNS),
            ("events", _EVENT_COLUMNS),
            ("evidence", _EVIDENCE_COLUMNS),
        ):
            columns = tuple(str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})"))
            if columns != expected:
                raise StorageError(f"Shard database schema for {table} is incompatible: {path}")
        runs = conn.execute("SELECT * FROM runs ORDER BY run_id").fetchall()
        events = conn.execute("SELECT * FROM events ORDER BY event_id").fetchall()
        evidence = conn.execute("SELECT * FROM evidence ORDER BY evidence_id").fetchall()
        for run in runs:
            _run_from_row(run)
        for item in evidence:
            _evidence_from_row(item)
        evidence_by_event: dict[str, list[Any]] = {}
        for item in evidence:
            evidence_by_event.setdefault(str(item["event_id"]), []).append(_evidence_from_row(item))
        for event in events:
            _event_from_row(event, evidence_by_event.get(str(event["event_id"]), []))
        return list(runs), list(events), list(evidence)
    except StorageError:
        raise
    except sqlite3.Error as exc:
        raise StorageError(f"Cannot validate shard database {path}: {exc}") from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise StorageError(
            f"Shard database contains invalid QAMesh records ({exc}): {path}"
        ) from exc
    finally:
        if conn is not None:
            conn.close()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_roots(db_path: Path) -> tuple[Path, ...]:
    return (db_path.parent / "artifacts", db_path.parent.parent / ".qamesh" / "artifacts")


def _source_artifact(db_path: Path, raw_path: str) -> Path | None:
    raw = Path(raw_path)
    if ".." in raw.parts:
        raise StorageError(f"Artifact path traversal is not allowed: {raw_path}")
    roots = tuple(root.resolve() for root in _artifact_roots(db_path))
    candidates = [raw] if raw.is_absolute() else [db_path.parent / raw, db_path.parent.parent / raw]
    for candidate in candidates:
        lexical = candidate
        while lexical != lexical.parent:
            if lexical.is_symlink():
                raise StorageError(f"Artifact symlink is not allowed: {lexical}")
            lexical = lexical.parent
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if not any(resolved == root or root in resolved.parents for root in roots):
            continue
        if resolved.is_file():
            return resolved
        raise StorageError(f"Artifact reference is not a file: {raw_path}")
    return None


def _reject_tree_symlinks(root: Path) -> None:
    if root.is_symlink():
        raise StorageError(f"Artifact directory symlink is not allowed: {root}")
    if not root.exists():
        return
    for parent, directories, files in os.walk(root, followlinks=False):
        current = Path(parent)
        for name in (*directories, *files):
            candidate = current / name
            if candidate.is_symlink():
                raise StorageError(f"Artifact symlink is not allowed: {candidate}")


def _copy_artifact(
    *,
    db_path: Path,
    raw_path: str,
    expected_sha256: str | None,
    artifact_stage: Path,
    artifact_final: Path,
    run_id: str,
    engine_name: str,
    evidence_id: str,
) -> tuple[str, str | None, dict[str, Any]]:
    for component, value in (("run_id", run_id), ("engine", engine_name)):
        if (
            value in {"", ".", ".."}
            or "/" in value
            or "\\" in value
            or any(char in value for char in '<>:"|?*\x00')
            or Path(value).is_absolute()
        ):
            raise StorageError(f"Unsafe {component} path component in shard data: {value!r}")
    source = _source_artifact(db_path, raw_path)
    destination_dir = artifact_stage / run_id / engine_name
    destination_dir.mkdir(parents=True, exist_ok=True)
    name = Path(raw_path).name or f"{evidence_id}.artifact"
    safe_name = "".join(char if char.isalnum() or char in "._-" else "_" for char in name)
    destination = destination_dir / f"{evidence_id}_{safe_name}"
    final_path = artifact_final / run_id / engine_name / f"{evidence_id}_{safe_name}"
    metadata: dict[str, Any] = {}
    if source is None:
        metadata["source_artifact_missing"] = True
        return str(final_path), expected_sha256, metadata
    actual_hash = _sha256(source)
    if expected_sha256 and actual_hash != expected_sha256:
        raise StorageError(
            f"Artifact checksum mismatch for {raw_path}: expected {expected_sha256}, "
            f"got {actual_hash}"
        )
    shutil.copyfile(source, destination)
    if _sha256(destination) != actual_hash:
        raise StorageError(f"Artifact checksum changed while copying: {raw_path}")
    return str(final_path), expected_sha256 or actual_hash, metadata


def _merge_run_record(
    run_rows: list[sqlite3.Row], event_rows: list[sqlite3.Row], suite: str
) -> RunRecord:
    all_runs = {run.run_id: run for run in (_run_from_row(row) for row in run_rows)}
    source_ids: set[str] = set()
    for run in all_runs.values():
        lineage = run.metadata.get("merged_from_runs")
        if isinstance(lineage, list):
            lineage_values = cast(list[Any], lineage)
            source_ids.update(item for item in lineage_values if isinstance(item, str))
        else:
            source_ids.add(run.run_id)
    by_id = {run_id: all_runs[run_id] for run_id in source_ids if run_id in all_runs}
    if not by_id:
        by_id = all_runs
    ordered_source_ids = sorted(by_id)
    if not ordered_source_ids:
        raise StorageError("Cannot create a combined run without source runs")
    event_by_id = {str(row["event_id"]): row for row in event_rows}
    events = [_event_from_row(row, []) for row in event_by_id.values()]
    errors = sum(event.status == EventStatus.ERROR for event in events)
    failures = sum(event.status == EventStatus.FAILED for event in events)
    skipped = sum(event.status == EventStatus.SKIPPED for event in events)
    status = RunStatus.ERROR if errors else (RunStatus.FAILED if failures else RunStatus.PASSED)
    digest = hashlib.sha256((suite + "\0" + "\0".join(ordered_source_ids)).encode()).hexdigest()
    start = min(run.started_at for run in by_id.values())
    end = max((run.ended_at or run.started_at) for run in by_id.values())
    provenance_values = [run.provenance for run in by_id.values()]
    provenance: RunProvenance | None = None
    if provenance_values and all(value is not None for value in provenance_values):
        present = cast(list[RunProvenance], provenance_values)
        if len({value.commit_sha for value in present}) == 1:
            first = present[0]
            provenance = first.model_copy(
                update={
                    "shard_id": None,
                    "run_attempt": (
                        first.run_attempt
                        if all(value.run_attempt == first.run_attempt for value in present)
                        else None
                    ),
                }
            )
    return RunRecord(
        run_id=f"merge-{digest[:24]}",
        project_name=next(iter(by_id.values())).project_name,
        environment=next(iter(by_id.values())).environment,
        engines=sorted({engine for run in by_id.values() for engine in run.engines}),
        status=status,
        trace_id=hashlib.sha256(("trace:" + digest).encode()).hexdigest()[:32],
        started_at=start,
        ended_at=end,
        duration_ms=round(max(0.0, (end - start).total_seconds() * 1000.0), 3),
        total_events=len(events),
        passed_events=sum(event.status == EventStatus.PASSED for event in events),
        failed_events=failures,
        skipped_events=skipped,
        error_events=errors,
        metadata={"merged_from_runs": ordered_source_ids, "suite": suite},
        provenance=provenance,
    )


def merge_databases(
    inputs: list[Path],
    output: Path,
    *,
    suite: str,
    combined_run: bool = False,
) -> dict[str, int | str]:
    """Validate and merge shard databases, atomically replacing database and artifacts."""
    output = Path(output)
    if output.is_symlink():
        raise StorageError(f"Merge output must not be a symlink: {output}")
    raw_inputs = [Path(path) for path in inputs]
    if any(path.is_symlink() for path in raw_inputs):
        raise StorageError("Shard database inputs must not be symlinks")
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    source_paths = sorted({path.resolve() for path in raw_inputs}, key=str)
    if output.is_file() and output not in source_paths:
        source_paths.insert(0, output)
    if not source_paths:
        raise StorageError("At least one shard database is required")
    if any(path == output and not output.is_file() for path in source_paths):
        raise StorageError("Merge output cannot be used as a missing input")

    validated = [(path, *_validate_database(path)) for path in source_paths]
    target = Path(output)
    artifacts = target.parent / "artifacts"
    stage_artifacts = Path(tempfile.mkdtemp(prefix=".qamesh-artifacts-", dir=target.parent))
    old_artifacts = target.parent / f".artifacts-backup-{os.getpid()}"
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=target.parent)
    os.close(fd)
    temp_db = Path(temp_name)
    backup_moved = False
    database_replaced = False
    try:
        if artifacts.exists():
            _reject_tree_symlinks(artifacts)
            shutil.copytree(artifacts, stage_artifacts, dirs_exist_ok=True)
        temp_store = SQLiteStore(temp_db)
        temp_store.initialize()
        temp_store.close()
        conn = sqlite3.connect(temp_db, timeout=15.0)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        run_rows_all: list[sqlite3.Row] = []
        event_rows_all: list[sqlite3.Row] = []
        counts = {"runs": 0, "events": 0, "artifacts": 0}
        combined_run_id = ""
        run_cols = ", ".join(_RUN_COLUMNS)
        event_cols = ", ".join(_EVENT_COLUMNS)
        evidence_cols = ", ".join(_EVIDENCE_COLUMNS)
        run_values = ", ".join("?" for _ in _RUN_COLUMNS)
        event_values = ", ".join("?" for _ in _EVENT_COLUMNS)
        evidence_values = ", ".join("?" for _ in _EVIDENCE_COLUMNS)
        run_insert = f"INSERT OR IGNORE INTO runs ({run_cols}) VALUES ({run_values})"
        event_insert = (
            f"INSERT INTO events ({event_cols}) VALUES ({event_values}) "
            "ON CONFLICT(event_id) DO UPDATE SET "
            + ", ".join(f"{column}=excluded.{column}" for column in _EVENT_COLUMNS[1:])
        )
        evidence_insert = (
            f"INSERT INTO evidence ({evidence_cols}) VALUES ({evidence_values}) "
            "ON CONFLICT(evidence_id) DO UPDATE SET "
            "event_id=excluded.event_id, run_id=excluded.run_id, path=excluded.path, "
            "media_type=excluded.media_type, sha256=excluded.sha256, "
            "description=excluded.description, metadata_json=excluded.metadata_json"
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            for db_path, runs, events, evidence in validated:
                for row in runs:
                    conn.execute(
                        run_insert,
                        tuple(row[column] for column in _RUN_COLUMNS),
                    )
                    run_rows_all.append(row)
                for row in events:
                    values = tuple(row[column] for column in _EVENT_COLUMNS)
                    conn.execute(event_insert, values)
                    event_rows_all.append(row)
                event_engine = {(str(row["event_id"]), str(row["engine_name"])) for row in events}
                for row in evidence:
                    event_id = str(row["event_id"])
                    engine_name = next(
                        (engine for eid, engine in event_engine if eid == event_id), "unknown"
                    )
                    new_path, checksum, extra_meta = _copy_artifact(
                        db_path=db_path,
                        raw_path=str(row["path"]),
                        expected_sha256=str(row["sha256"]) if row["sha256"] else None,
                        artifact_stage=stage_artifacts,
                        artifact_final=artifacts,
                        run_id=str(row["run_id"]),
                        engine_name=engine_name,
                        evidence_id=str(row["evidence_id"]),
                    )
                    metadata = json.loads(str(row["metadata_json"]))
                    metadata.update(extra_meta)
                    conn.execute(
                        evidence_insert,
                        (
                            row["evidence_id"],
                            row["event_id"],
                            row["run_id"],
                            row["kind"],
                            new_path,
                            row["media_type"],
                            checksum,
                            row["description"],
                            json.dumps(metadata),
                        ),
                    )
                    counts["artifacts"] += 1
            if combined_run:
                combined = _merge_run_record(run_rows_all, event_rows_all, suite)
                combined_run_id = combined.run_id
                conn.execute(
                    f"INSERT INTO runs ({run_cols}) VALUES ({run_values}) "
                    "ON CONFLICT(run_id) DO UPDATE SET metadata_json=excluded.metadata_json, "
                    "status=excluded.status, ended_at=excluded.ended_at, "
                    "duration_ms=excluded.duration_ms, "
                    "total_events=excluded.total_events, passed_events=excluded.passed_events, "
                    "failed_events=excluded.failed_events, skipped_events=excluded.skipped_events, "
                    "error_events=excluded.error_events, "
                    "provenance_json=excluded.provenance_json",
                    (
                        combined.run_id,
                        combined.schema_version,
                        combined.project_name,
                        combined.environment,
                        json.dumps(combined.engines),
                        combined.status.value,
                        combined.trace_id,
                        combined.started_at.isoformat(),
                        combined.ended_at.isoformat() if combined.ended_at else None,
                        combined.duration_ms,
                        combined.total_events,
                        combined.passed_events,
                        combined.failed_events,
                        combined.skipped_events,
                        combined.error_events,
                        json.dumps(combined.metadata),
                        combined.provenance.model_dump_json() if combined.provenance else None,
                    ),
                )
            counts["runs"] = int(conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0])
            counts["events"] = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        if old_artifacts.exists():
            shutil.rmtree(old_artifacts)
        if artifacts.exists():
            artifacts.rename(old_artifacts)
            backup_moved = True
        stage_artifacts.rename(artifacts)
        os.replace(temp_db, target)
        database_replaced = True
        if old_artifacts.exists():
            shutil.rmtree(old_artifacts, ignore_errors=True)
        return {**counts, "combined_run_id": combined_run_id}
    except Exception:
        if not database_replaced and backup_moved and old_artifacts.exists():
            if artifacts.exists():
                shutil.rmtree(artifacts)
            old_artifacts.rename(artifacts)
        raise
    finally:
        if temp_db.exists():
            temp_db.unlink()
        if stage_artifacts.exists():
            shutil.rmtree(stage_artifacts)
        if not database_replaced and old_artifacts.exists() and not artifacts.exists():
            old_artifacts.rename(artifacts)
