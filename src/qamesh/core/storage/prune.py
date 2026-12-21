"""Safe run and orphaned artifact retention for SQLite histories."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from qamesh.core.storage.base import StorageError


def prune_runs(
    db_path: Path,
    *,
    artifacts_dir: Path,
    keep_last: int,
    max_age_days: int,
    dry_run: bool = True,
) -> dict[str, object]:
    """Preview or atomically delete runs outside both retention windows."""
    if keep_last < 0 or max_age_days < 0:
        raise StorageError("Retention values must be zero or greater")
    if Path(db_path).is_symlink():
        raise StorageError(f"QAMesh database must not be a symlink: {db_path}")
    database = db_path.resolve()
    if not database.is_file():
        raise StorageError(f"QAMesh database does not exist: {database}")
    raw_artifact_root = Path(artifacts_dir)
    if raw_artifact_root.is_symlink():
        raise StorageError(f"Artifact root must not be a symlink: {raw_artifact_root}")
    artifact_root = raw_artifact_root.resolve()
    if artifact_root.is_symlink():
        raise StorageError(f"Artifact root must not be a symlink: {artifact_root}")
    if artifact_root.exists() and not artifact_root.is_dir():
        raise StorageError(f"Artifact root is not a directory: {artifact_root}")

    conn: sqlite3.Connection | None = None
    staged_root: Path | None = None
    moved_dirs: list[tuple[Path, Path]] = []
    try:
        conn = sqlite3.connect(database, timeout=15.0)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        all_runs = conn.execute(
            "SELECT run_id, started_at, status FROM runs ORDER BY started_at DESC"
        ).fetchall()
        now = datetime.now(UTC)
        cutoff = now - timedelta(days=max_age_days)
        keep_ids = {str(row["run_id"]) for row in all_runs[:keep_last]}
        delete_ids: list[str] = []
        for row in all_runs:
            run_id = str(row["run_id"])
            try:
                started = datetime.fromisoformat(str(row["started_at"]))
                started = started.replace(tzinfo=UTC) if started.tzinfo is None else started
            except ValueError as exc:
                raise StorageError(f"Invalid run timestamp for {run_id}") from exc
            if run_id not in keep_ids and started < cutoff and str(row["status"]) != "running":
                delete_ids.append(run_id)

        existing_run_ids = {str(row["run_id"]) for row in all_runs}
        keep_after = existing_run_ids - set(delete_ids)
        directories: list[Path] = []
        artifact_children = artifact_root.iterdir() if artifact_root.exists() else ()
        for child in artifact_children:
            if child.is_symlink():
                raise StorageError(f"Artifact directory symlink is not allowed: {child}")
            if child.is_dir() and child.name not in keep_after:
                directories.append(child)
        event_count = 0
        if delete_ids:
            placeholders = ",".join("?" for _ in delete_ids)
            event_count = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM events WHERE run_id IN ({placeholders})", delete_ids
                ).fetchone()[0]
            )

        summary: dict[str, object] = {
            "dry_run": dry_run,
            "runs": len(delete_ids),
            "events": event_count,
            "artifact_dirs": len(directories),
            "run_ids": delete_ids,
            "artifact_paths": [str(item) for item in directories],
        }
        if dry_run:
            conn.rollback()
            return summary

        if directories:
            staged_root = Path(tempfile.mkdtemp(prefix=".qamesh-prune-", dir=artifact_root.parent))
        for directory in directories:
            assert staged_root is not None
            staged = staged_root / directory.name
            directory.rename(staged)
            moved_dirs.append((staged, directory))
        if delete_ids:
            placeholders = ",".join("?" for _ in delete_ids)
            conn.execute(f"DELETE FROM runs WHERE run_id IN ({placeholders})", delete_ids)
        conn.commit()
        conn.close()
        conn = None
        if staged_root is not None:
            shutil.rmtree(staged_root, ignore_errors=True)
        staged_root = None
        return summary
    except Exception as exc:
        if conn is not None:
            conn.rollback()
        for staged, original in reversed(moved_dirs):
            if staged.exists() and not original.exists():
                staged.rename(original)
        if isinstance(exc, StorageError):
            raise
        raise StorageError(f"Failed to prune QAMesh history: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()
        if staged_root is not None and staged_root.exists():
            shutil.rmtree(staged_root, ignore_errors=True)
