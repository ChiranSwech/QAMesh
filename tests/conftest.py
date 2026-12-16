"""Shared pytest fixtures for QAMesh unit, integration, and contract suites."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from qamesh.core.config import ExecutionConfig, QAMeshConfig, StorageConfig
from qamesh.core.plugins import PluginRegistry
from qamesh.core.storage import SQLiteStore
from qamesh.engines.dummy import DummyEnginePlugin


@pytest.fixture()
def tmp_config(tmp_path: Path) -> QAMeshConfig:
    """Provide an isolated QAMeshConfig writing DB and artifacts under tmp_path."""
    return QAMeshConfig(
        project_name="test-suite-project",
        environment="ci",
        storage=StorageConfig(sqlite_path=tmp_path / "qamesh.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "artifacts"),
    )


@pytest.fixture()
def sqlite_store(tmp_path: Path) -> Iterator[SQLiteStore]:
    """Provide an initialized file-backed SQLiteStore cleaned up after each test."""
    store = SQLiteStore(tmp_path / "store.db")
    store.initialize()
    try:
        yield store
    finally:
        store.close()


@pytest.fixture()
def dummy_registry() -> PluginRegistry:
    """Provide an isolated PluginRegistry containing DummyEnginePlugin."""
    registry = PluginRegistry()
    registry.register_plugin(DummyEnginePlugin(), name="dummy")
    return registry
