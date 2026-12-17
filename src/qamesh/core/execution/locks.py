"""Session ownership lock manager preventing conflicting browser/device control."""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from qamesh.core.execution.subprocess_utils import is_pid_alive


def _lock_filename(resource_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", resource_id).strip("_")[:100] or "lock"
    return f"{safe}.lock"


class SessionLockError(Exception):
    """Raised when an agent or runner attempts to use an already-locked session."""


class SessionLockManager:
    """Thread-safe and optionally cross-process lock manager keyed by resource identifier."""

    def __init__(self, *, lock_dir: Path | None = None) -> None:
        self._guard = threading.Lock()
        self._owners: dict[str, str] = {}
        self._lock_dir = lock_dir.resolve() if lock_dir is not None else None

    def _lock_path(self, resource_id: str) -> Path | None:
        if self._lock_dir is None:
            return None
        return self._lock_dir / _lock_filename(resource_id)

    @staticmethod
    def _read_lock_record(lock_path: Path) -> dict[str, Any] | None:
        try:
            raw: object = json.loads(lock_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if isinstance(raw, dict):
            return cast(dict[str, Any], raw)
        return None

    def _acquire_file_lock(self, lock_path: Path, resource_id: str, owner_id: str) -> None:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "resource_id": resource_id,
                "owner_id": owner_id,
                "pid": os.getpid(),
                "acquired_at": datetime.now(UTC).isoformat(),
            }
        )
        for _attempt in range(2):
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                return
            except FileExistsError:
                holder_owner = "unknown"
                holder_pid: int | None = None
                raw_record = self._read_lock_record(lock_path)
                if raw_record is not None:
                    holder_owner = str(raw_record.get("owner_id") or "unknown")
                    raw_pid = raw_record.get("pid")
                    holder_pid = int(raw_pid) if isinstance(raw_pid, int) else None

                if holder_pid is not None and not is_pid_alive(holder_pid):
                    lock_path.unlink(missing_ok=True)
                    continue
                if holder_pid == os.getpid() and holder_owner == owner_id:
                    return
                raise SessionLockError(
                    f"Session '{resource_id}' is currently owned by '{holder_owner}' "
                    f"(pid={holder_pid})"
                ) from None
        raise SessionLockError(f"Failed to acquire cross-process lock for '{resource_id}'")

    def _release_file_lock(self, lock_path: Path, resource_id: str, owner_id: str) -> None:
        if not lock_path.exists():
            return
        raw_record = self._read_lock_record(lock_path)
        if raw_record is not None:
            holder_owner = str(raw_record.get("owner_id") or "")
            holder_pid = raw_record.get("pid")
            if (
                holder_owner
                and holder_owner != owner_id
                and isinstance(holder_pid, int)
                and is_pid_alive(holder_pid)
            ):
                raise SessionLockError(
                    f"Cannot release session '{resource_id}': owned by '{holder_owner}'"
                )
        lock_path.unlink(missing_ok=True)

    def acquire(self, resource_id: str, owner_id: str) -> None:
        """Acquire exclusive ownership of a browser or device resource."""
        with self._guard:
            existing = self._owners.get(resource_id)
            if existing is not None and existing != owner_id:
                raise SessionLockError(
                    f"Session '{resource_id}' is currently owned by '{existing}'"
                )
            lock_path = self._lock_path(resource_id)
            if lock_path is not None:
                self._acquire_file_lock(lock_path, resource_id, owner_id)
            self._owners[resource_id] = owner_id

    def release(self, resource_id: str, owner_id: str) -> None:
        """Release ownership if held by the specified owner."""
        with self._guard:
            existing = self._owners.get(resource_id)
            lock_path = self._lock_path(resource_id)
            if existing is None:
                if lock_path is not None and lock_path.exists():
                    self._release_file_lock(lock_path, resource_id, owner_id)
                return
            if existing != owner_id:
                raise SessionLockError(
                    f"Cannot release session '{resource_id}': owned by '{existing}'"
                )
            if lock_path is not None:
                self._release_file_lock(lock_path, resource_id, owner_id)
            del self._owners[resource_id]

    def current_owner(self, resource_id: str) -> str | None:
        """Return the current owner for a resource, if locked."""
        with self._guard:
            in_mem = self._owners.get(resource_id)
            if in_mem is not None:
                return in_mem
            lock_path = self._lock_path(resource_id)
            if lock_path is not None and lock_path.is_file():
                raw_record = self._read_lock_record(lock_path)
                if raw_record is not None:
                    pid = raw_record.get("pid")
                    if isinstance(pid, int) and not is_pid_alive(pid):
                        lock_path.unlink(missing_ok=True)
                        return None
                    return str(raw_record.get("owner_id") or "")
                return None
            return None

    @contextmanager
    def hold(self, resource_id: str, owner_id: str) -> Generator[None]:
        """Context manager guaranteeing release of a session lock."""
        self.acquire(resource_id, owner_id)
        try:
            yield
        finally:
            self.release(resource_id, owner_id)
