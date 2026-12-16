"""Session ownership lock manager preventing conflicting browser/device control."""

from __future__ import annotations

import threading
from collections.abc import Generator
from contextlib import contextmanager


class SessionLockError(Exception):
    """Raised when an agent or runner attempts to use an already-locked session."""


class SessionLockManager:
    """Thread-safe advisory lock manager keyed by resource/session identifier."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._owners: dict[str, str] = {}

    def acquire(self, resource_id: str, owner_id: str) -> None:
        """Acquire exclusive ownership of a browser or device resource."""
        with self._guard:
            existing = self._owners.get(resource_id)
            if existing is not None and existing != owner_id:
                raise SessionLockError(
                    f"Session '{resource_id}' is currently owned by '{existing}'"
                )
            self._owners[resource_id] = owner_id

    def release(self, resource_id: str, owner_id: str) -> None:
        """Release ownership if held by the specified owner."""
        with self._guard:
            existing = self._owners.get(resource_id)
            if existing is None:
                return
            if existing != owner_id:
                raise SessionLockError(
                    f"Cannot release session '{resource_id}': owned by '{existing}'"
                )
            del self._owners[resource_id]

    def current_owner(self, resource_id: str) -> str | None:
        """Return the current owner for a resource, if locked."""
        with self._guard:
            return self._owners.get(resource_id)

    @contextmanager
    def hold(self, resource_id: str, owner_id: str) -> Generator[None]:
        """Context manager guaranteeing release of a session lock."""
        self.acquire(resource_id, owner_id)
        try:
            yield
        finally:
            self.release(resource_id, owner_id)
