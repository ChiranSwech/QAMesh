"""Execution context helpers for creating run IDs, artifact directories, and hashes."""

from __future__ import annotations

import hashlib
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


def compute_file_sha256(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of a file on disk."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
