"""Offline, versioned requirements inventories for complete coverage reporting."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from pydantic import Field, model_validator

from qamesh.core.events.schema_v1 import StrictSchemaModel

_MAX_INVENTORY_BYTES = 5 * 1024 * 1024
_MAX_REQUIREMENTS = 100_000


class RequirementInventoryItem(StrictSchemaModel):
    """One externally identified requirement in a project snapshot."""

    external_id: str = Field(min_length=1, max_length=300)
    title: str = Field(default="", max_length=2000)
    status: str = Field(default="", max_length=100)
    project: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def _trim_external_id(self) -> RequirementInventoryItem:
        trimmed = self.external_id.strip()
        if not trimmed or trimmed != self.external_id:
            raise ValueError("Requirement external_id must be non-empty and trimmed")
        return self


class RequirementInventory(StrictSchemaModel):
    """Portable immutable inventory snapshot imported from JSON or CSV."""

    source: str = Field(min_length=1, max_length=200)
    synced_at: datetime
    snapshot_version: str = Field(min_length=1, max_length=128)
    project: str = ""
    items: list[RequirementInventoryItem] = Field(max_length=_MAX_REQUIREMENTS)

    @model_validator(mode="after")
    def _validate_snapshot(self) -> RequirementInventory:
        if self.synced_at.tzinfo is None:
            raise ValueError("Requirement inventory synced_at must include a timezone")
        identifiers = [item.external_id for item in self.items]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Requirement inventory contains duplicate external IDs")
        return self

    @property
    def requirement_ids(self) -> tuple[str, ...]:
        return tuple(item.external_id for item in self.items)

    @property
    def details(self) -> dict[str, dict[str, str]]:
        return {
            item.external_id: {
                "title": item.title,
                "external_status": item.status,
                "project": item.project or self.project,
            }
            for item in self.items
        }

    def is_stale(self, *, now: datetime | None = None, max_age_days: int = 30) -> bool:
        reference = now or datetime.now(UTC)
        if reference.tzinfo is None:
            raise ValueError("Staleness reference time must include a timezone")
        return self.synced_at < reference - timedelta(days=max_age_days)


def _parse_synced_at(value: object) -> datetime:
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Inventory synced_at must be an ISO-8601 timestamp") from exc
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return datetime.now(UTC)


def load_requirement_inventory(
    path: Path,
    *,
    source: str | None = None,
) -> RequirementInventory:
    """Load a bounded JSON/CSV export without making live ticket-system requests."""
    try:
        if not path.is_file():
            raise ValueError(f"Requirements inventory is not a file: {path}")
        size = path.stat().st_size
        if size <= 0 or size > _MAX_INVENTORY_BYTES:
            raise ValueError(f"Requirements inventory must be 1 to {_MAX_INVENTORY_BYTES} bytes")
        raw = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError(f"Cannot read requirements inventory {path}: {exc}") from exc

    now = datetime.now(UTC)
    suffix = path.suffix.lower()
    items: list[object]
    metadata: dict[str, Any]
    if suffix == ".csv":
        reader = csv.DictReader(io.StringIO(raw))
        if not reader.fieldnames or not ({"id", "external_id", "key"} & set(reader.fieldnames)):
            raise ValueError("Inventory CSV requires an id, external_id, or key column")
        id_field = next(
            field for field in ("external_id", "id", "key") if field in reader.fieldnames
        )
        items = [
            {
                "external_id": str(row.get(id_field, "") or ""),
                "title": str(row.get("title", "") or ""),
                "status": str(row.get("status", "") or ""),
                "project": str(row.get("project", "") or ""),
            }
            for row in reader
        ]
        metadata: dict[str, Any] = {}
    elif suffix == ".json":
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ValueError(f"Invalid requirements inventory JSON: {exc}") from exc
        if isinstance(parsed, list):
            items = cast(list[object], parsed)
            metadata = {}
        elif isinstance(parsed, dict):
            json_metadata = cast(dict[str, Any], parsed)
            raw_items = json_metadata.get("requirements", json_metadata.get("items"))
            if not isinstance(raw_items, list):
                raise ValueError("Inventory JSON must be an array or contain a requirements array")
            items = cast(list[object], raw_items)
            metadata = json_metadata
        else:
            raise ValueError("Inventory JSON must be an array or contain a requirements array")
    else:
        raise ValueError("Requirements inventory must use .json or .csv")

    if not items or len(items) > _MAX_REQUIREMENTS:
        raise ValueError(f"Requirements inventory must contain 1 to {_MAX_REQUIREMENTS} items")
    normalized: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each requirement inventory entry must be an object or CSV row")
        item = cast(dict[str, Any], item)
        identifier = item.get("external_id", item.get("id", item.get("key", "")))
        normalized.append(
            {
                "external_id": str(identifier).strip(),
                "title": str(item.get("title", "") or "").strip(),
                "status": str(item.get("status", "") or "").strip(),
                "project": str(item.get("project", "") or "").strip(),
            }
        )
    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    snapshot_version = str(
        metadata.get("snapshot_version") or hashlib.sha256(canonical.encode()).hexdigest()
    )
    synced_at = _parse_synced_at(metadata.get("synced_at")) if metadata else now
    return RequirementInventory(
        source=source or str(metadata.get("source") or path.stem),
        synced_at=synced_at,
        snapshot_version=snapshot_version,
        project=str(metadata.get("project") or ""),
        items=[RequirementInventoryItem.model_validate(item) for item in normalized],
    )
