"""Validated, optional test impact maps for explainable changed-file selection."""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path
from typing import ClassVar, Literal

import yaml
from pydantic import Field

from qamesh.core.events.schema_v1 import StrictSchemaModel


class ImpactMapRule(StrictSchemaModel):
    """Connect a path glob to stable test IDs with an explicit evidence source."""

    path_glob: str = Field(min_length=1)
    test_ids: tuple[str, ...] = Field(min_length=1)
    source: Literal["explicit_mapping", "coverage"] = "explicit_mapping"
    rationale: str | None = None


class TestImpactMap(StrictSchemaModel):
    """Versioned local mapping from changed paths to stable QAMesh test identities."""

    __test__: ClassVar[bool] = False
    schema_version: Literal["1"] = "1"
    rules: tuple[ImpactMapRule, ...] = ()

    def matching_rules(self, changed_path: str) -> tuple[ImpactMapRule, ...]:
        """Return matching rules using normalized, case-insensitive POSIX paths."""
        path = changed_path.replace("\\", "/").lstrip("./").casefold()
        return tuple(
            rule
            for rule in self.rules
            if fnmatch.fnmatchcase(path, rule.path_glob.replace("\\", "/").casefold())
        )


def load_test_impact_map(path: Path) -> TestImpactMap:
    """Load and validate a bounded JSON/YAML impact map without executing input code."""
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"Impact map must be a regular file: {source}")
    if source.stat().st_size > 1_048_576:
        raise ValueError("Impact map exceeds the 1 MiB size limit")
    try:
        raw_text = source.read_text(encoding="utf-8")
        if source.suffix.casefold() == ".json":
            payload = json.loads(raw_text)
        else:
            payload = yaml.safe_load(raw_text)
        if not isinstance(payload, dict):
            raise ValueError("Impact map must contain a top-level object")
        return TestImpactMap.model_validate(payload)
    except (OSError, UnicodeError, json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"Cannot read impact map '{source}': {exc}") from exc
