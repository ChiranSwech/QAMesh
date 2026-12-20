"""Process-wide tracking of active/unresolved engine workers to prevent resource conflicts."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


@dataclass(slots=True)
class TrackedEngineWorker:
    """Metadata tracking an active or stopping in-process engine worker thread."""

    engine_name: str
    adapter_id: int
    run_id: str
    thread: threading.Thread
    teardown_done: threading.Event = field(default_factory=threading.Event)


class ActiveWorkerGuard:
    """Coordinates exclusive in-process engine access when timed-out threads are stopping."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[str, TrackedEngineWorker] = {}

    def _prune_unlocked(self) -> None:
        finished = [
            key
            for key, entry in self._active.items()
            if entry.teardown_done.is_set() and not entry.thread.is_alive()
        ]
        for key in finished:
            self._active.pop(key, None)

    def find_active_conflict(
        self,
        engine_name: str,
        adapter: object,
        *,
        settle_wait_seconds: float = 0.05,
    ) -> TrackedEngineWorker | None:
        """Return an active worker conflicting with *engine_name* or *adapter*, else None."""
        adapter_id = id(adapter)
        with self._lock:
            self._prune_unlocked()
            match: TrackedEngineWorker | None = None
            for entry in self._active.values():
                if entry.engine_name == engine_name or entry.adapter_id == adapter_id:
                    match = entry
                    break
        if match is None:
            return None

        if not match.thread.is_alive() and not match.teardown_done.is_set():
            match.teardown_done.wait(timeout=settle_wait_seconds)

        with self._lock:
            self._prune_unlocked()
            for entry in self._active.values():
                if entry.engine_name == engine_name or entry.adapter_id == adapter_id:
                    return entry
        return None

    def register(
        self,
        engine_name: str,
        adapter: object,
        *,
        run_id: str,
        thread: threading.Thread,
        teardown_done: threading.Event,
    ) -> None:
        """Register an in-process worker thread as owning *engine_name*."""
        key = f"{engine_name}:{run_id}:{id(adapter)}"
        with self._lock:
            self._prune_unlocked()
            self._active[key] = TrackedEngineWorker(
                engine_name=engine_name,
                adapter_id=id(adapter),
                run_id=run_id,
                thread=thread,
                teardown_done=teardown_done,
            )

    def release(self, engine_name: str, adapter: object, *, run_id: str) -> None:
        """Release the tracking record once execution and teardown have fully stopped."""
        key = f"{engine_name}:{run_id}:{id(adapter)}"
        with self._lock:
            self._active.pop(key, None)
            self._prune_unlocked()


ACTIVE_WORKER_GUARD = ActiveWorkerGuard()
