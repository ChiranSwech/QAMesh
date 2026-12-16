"""Execution context helpers for creating run IDs and artifact directories."""

from __future__ import annotations

import uuid
from pathlib import Path


def new_run_id() -> str:
    """Return a unique run identifier."""
    return uuid.uuid4().hex[:16]


def prepare_artifacts_dir(base_dir: Path, run_id: str) -> Path:
    """Create and return the per-run artifact directory."""
    run_dir = base_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir
