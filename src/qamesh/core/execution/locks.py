"""Session ownership lock manager preventing conflicting browser/device control."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from qamesh.core.contracts.engine import SessionLock
from qamesh.core.execution.subprocess_utils import is_pid_alive


def _lock_filename(resource_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", resource_id).strip("_")[:88] or "lock"
    digest = hashlib.sha256(resource_id.encode("utf-8")).hexdigest()[:8]
    return f"{safe}_{digest}.lock"


class SessionLockError(Exception):
    """Raised when an agent or runner attempts to use an already-locked session."""


class SessionLockManager:
    """Thread-safe and optionally cross-process lock manager keyed by resource identifier."""

    def __init__(self, *, lock_dir: Path | None = None) -> None:
        self._guard = threading.Lock()
        self._owners: dict[str, str] = {}
        self._owner_counts: dict[str, int] = {}
        self._lock_ids: dict[str, str] = {}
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

    @classmethod
    def _unlink_if_matches(
        cls,
        lock_path: Path,
        expected_stat: os.stat_result,
        *,
        expected_lock_id: str | None = None,
    ) -> bool:
        try:
            current = lock_path.stat()
        except FileNotFoundError:
            return False
        except OSError:
            return False
        if (
            current.st_dev,
            current.st_ino,
            current.st_mtime_ns,
            current.st_size,
        ) != (
            expected_stat.st_dev,
            expected_stat.st_ino,
            expected_stat.st_mtime_ns,
            expected_stat.st_size,
        ):
            return False
        if expected_lock_id is not None:
            record = cls._read_lock_record(lock_path)
            if record is None or record.get("lock_id") != expected_lock_id:
                return False
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def _acquire_file_lock(self, lock_path: Path, resource_id: str, owner_id: str) -> str:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        current_host = socket.gethostname()
        lock_id = uuid.uuid4().hex
        payload = json.dumps(
            {
                "lock_id": lock_id,
                "resource_id": resource_id,
                "owner_id": owner_id,
                "pid": os.getpid(),
                "hostname": current_host,
                "acquired_at": datetime.now(UTC).isoformat(),
            }
        )
        for _attempt in range(3):
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write(payload)
                except Exception:
                    with suppress(OSError):
                        lock_path.unlink(missing_ok=True)
                    raise
                return lock_id
            except FileExistsError:
                try:
                    existing_stat = lock_path.stat()
                except FileNotFoundError:
                    continue

                raw_record = self._read_lock_record(lock_path)
                if raw_record is None:
                    # Brief pause in case creator just opened the file before writing payload
                    time.sleep(0.05)
                    raw_record = self._read_lock_record(lock_path)
                    if raw_record is None:
                        age = time.time() - existing_stat.st_mtime
                        if age >= 0.5 or existing_stat.st_size == 0:
                            self._unlink_if_matches(lock_path, existing_stat)
                            continue

                holder_owner = "unknown"
                holder_pid: int | None = None
                holder_host: str | None = None
                holder_lock_id: str | None = None
                if raw_record is not None:
                    holder_owner = str(raw_record.get("owner_id") or "unknown")
                    raw_pid = raw_record.get("pid")
                    holder_pid = int(raw_pid) if isinstance(raw_pid, int) else None
                    raw_host = raw_record.get("hostname")
                    holder_host = str(raw_host) if isinstance(raw_host, str) else None
                    raw_lock_id = raw_record.get("lock_id")
                    holder_lock_id = str(raw_lock_id) if isinstance(raw_lock_id, str) else None

                same_host = holder_host is not None and holder_host == current_host
                if same_host and holder_pid is not None and not is_pid_alive(holder_pid):
                    self._unlink_if_matches(
                        lock_path,
                        existing_stat,
                        expected_lock_id=holder_lock_id,
                    )
                    continue
                if same_host and holder_pid == os.getpid() and holder_owner == owner_id:
                    return holder_lock_id or lock_id
                raise SessionLockError(
                    f"Session '{resource_id}' is currently owned by '{holder_owner}' "
                    f"(pid={holder_pid}, host={holder_host!r})"
                ) from None
        raise SessionLockError(f"Failed to acquire cross-process lock for '{resource_id}'")

    def _release_file_lock(
        self,
        lock_path: Path,
        resource_id: str,
        owner_id: str,
        *,
        expected_lock_id: str | None = None,
    ) -> None:
        try:
            existing_stat = lock_path.stat()
        except FileNotFoundError:
            return
        raw_record = self._read_lock_record(lock_path)
        current_host = socket.gethostname()
        if raw_record is None:
            raise SessionLockError(
                f"Cannot release session '{resource_id}': lock file owner is unknown or corrupt"
            )

        holder_owner = raw_record.get("owner_id")
        holder_pid = raw_record.get("pid")
        holder_host = raw_record.get("hostname")
        holder_lock_id = raw_record.get("lock_id")
        if not isinstance(holder_owner, str) or not holder_owner:
            raise SessionLockError(
                f"Cannot release session '{resource_id}': lock file lacks owner identity"
            )
        if not isinstance(holder_host, str) or holder_host != current_host:
            raise SessionLockError(
                f"Cannot release remote/foreign lock for session '{resource_id}' "
                f"(host={holder_host!r})"
            )
        if not isinstance(holder_pid, int) or holder_pid != os.getpid():
            raise SessionLockError(
                f"Cannot release session '{resource_id}': owned by process pid={holder_pid!r}"
            )
        if holder_owner != owner_id:
            raise SessionLockError(
                f"Cannot release session '{resource_id}': owned by '{holder_owner}'"
            )
        if expected_lock_id is not None and holder_lock_id != expected_lock_id:
            raise SessionLockError(
                f"Cannot release session '{resource_id}': lock file was replaced concurrently"
            )
        expected_id = str(holder_lock_id) if isinstance(holder_lock_id, str) else expected_lock_id
        deleted = self._unlink_if_matches(
            lock_path,
            existing_stat,
            expected_lock_id=expected_id,
        )
        if not deleted and lock_path.exists():
            raise SessionLockError(
                f"Cannot release session '{resource_id}': lock file modified during release"
            )

    def acquire(
        self,
        resource_id: str,
        owner_id: str,
        *,
        wait_timeout_seconds: float = 0.0,
    ) -> None:
        """Acquire exclusive ownership of a browser or device resource."""
        wait_deadline = (
            time.monotonic() + max(0.0, wait_timeout_seconds)
            if wait_timeout_seconds > 0.0
            else None
        )
        delay = 0.02
        while True:
            try:
                with self._guard:
                    existing = self._owners.get(resource_id)
                    if existing is not None:
                        if existing == owner_id:
                            self._owner_counts[resource_id] = (
                                self._owner_counts.get(resource_id, 1) + 1
                            )
                            return
                        raise SessionLockError(
                            f"Session '{resource_id}' is currently owned by '{existing}'"
                        )
                    lock_path = self._lock_path(resource_id)
                    if lock_path is not None:
                        lock_id = self._acquire_file_lock(lock_path, resource_id, owner_id)
                        self._lock_ids[resource_id] = lock_id
                    self._owners[resource_id] = owner_id
                    self._owner_counts[resource_id] = 1
                    return
            except SessionLockError:
                if wait_deadline is None:
                    raise
                rem = wait_deadline - time.monotonic()
                if rem <= 0.0:
                    raise
                time.sleep(min(delay, rem))
                delay = min(0.1, delay * 1.5)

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
            count = self._owner_counts.get(resource_id, 1) - 1
            if count > 0:
                self._owner_counts[resource_id] = count
                return
            if lock_path is not None:
                expected_lock_id = self._lock_ids.get(resource_id)
                self._release_file_lock(
                    lock_path,
                    resource_id,
                    owner_id,
                    expected_lock_id=expected_lock_id,
                )
                self._lock_ids.pop(resource_id, None)
            del self._owners[resource_id]
            self._owner_counts.pop(resource_id, None)

    def current_owner(self, resource_id: str) -> str | None:
        """Return the current owner for a resource, if locked."""
        with self._guard:
            in_mem = self._owners.get(resource_id)
            if in_mem is not None:
                return in_mem
            lock_path = self._lock_path(resource_id)
            if lock_path is not None and lock_path.is_file():
                try:
                    existing_stat = lock_path.stat()
                except FileNotFoundError:
                    return None
                raw_record = self._read_lock_record(lock_path)
                if raw_record is not None:
                    pid = raw_record.get("pid")
                    host = raw_record.get("hostname")
                    same_host = isinstance(host, str) and host == socket.gethostname()
                    if same_host and isinstance(pid, int) and not is_pid_alive(pid):
                        lock_id_raw = raw_record.get("lock_id")
                        self._unlink_if_matches(
                            lock_path,
                            existing_stat,
                            expected_lock_id=(
                                str(lock_id_raw) if isinstance(lock_id_raw, str) else None
                            ),
                        )
                        return None
                    return str(raw_record.get("owner_id") or "")
                if (time.time() - existing_stat.st_mtime) >= 0.5 or existing_stat.st_size == 0:
                    self._unlink_if_matches(lock_path, existing_stat)
                return None
            return None

    @contextmanager
    def hold(
        self,
        resource_id: str,
        owner_id: str,
        *,
        wait_timeout_seconds: float = 0.0,
    ) -> Generator[None]:
        """Context manager guaranteeing release of a session lock."""
        self.acquire(resource_id, owner_id, wait_timeout_seconds=wait_timeout_seconds)
        try:
            yield
        finally:
            self.release(resource_id, owner_id)


@contextmanager
def hold_session_lock(
    locks: SessionLock | None,
    resource_id: str,
    owner_id: str,
    *,
    wait_timeout_seconds: float = 0.0,
) -> Generator[None]:
    """Acquire an optional SessionLock with bounded wait retries when supported."""
    if locks is None:
        yield
        return
    if isinstance(locks, SessionLockManager) and wait_timeout_seconds > 0.0:
        with locks.hold(
            resource_id,
            owner_id,
            wait_timeout_seconds=wait_timeout_seconds,
        ):
            yield
        return
    with locks.hold(resource_id, owner_id):
        yield
