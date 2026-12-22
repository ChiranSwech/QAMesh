"""SQLite migration coverage for the event-page indexes."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from qamesh.core.storage import SQLiteStore


def test_legacy_database_migrates_before_creating_retry_page_index(tmp_path: Path) -> None:
    database = tmp_path / "legacy.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (2, 'legacy')"
        )
        connection.execute(
            "CREATE TABLE runs (run_id TEXT PRIMARY KEY, started_at TEXT, status TEXT)"
        )
        connection.execute(
            "CREATE TABLE events ("
            "event_id TEXT PRIMARY KEY, run_id TEXT, trace_id TEXT, engine_name TEXT, "
            "status TEXT, error_fingerprint TEXT, suite_name TEXT, test_case TEXT, "
            "started_at TEXT, tags_json TEXT, metadata_json TEXT)"
        )

    store = SQLiteStore(database)
    store.initialize()
    try:
        connection = store._connection()
        run_columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(runs)")}
        event_columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(events)")}
        index_names = {str(row[1]) for row in connection.execute("PRAGMA index_list(events)")}
        assert "provenance_json" in run_columns
        assert {"test_id", "retry_attempt", "dimensions_json"} <= event_columns
        assert "idx_events_run_started_retry_event" in index_names
    finally:
        store.close()
