"""Isolated OS subprocess worker enabling guaranteed hard termination of engines."""

from __future__ import annotations

import importlib
import inspect
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineContext,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events.redaction import redact_event, redact_text
from qamesh.core.events.schema_v1 import EventSchemaV1, RunStatus
from qamesh.core.execution.locks import SessionLockManager
from qamesh.core.execution.subprocess_utils import terminate_process_tree

_EVENT_PREFIX = "__QAMESH_EVENT__:"
_RESULT_PREFIX = "__QAMESH_RESULT__:"
_ERROR_PREFIX = "__QAMESH_ERROR__:"


def resolve_adapter_import_spec(adapter: EngineAdapter) -> str:
    """Return 'module:qualname' for top-level adapters eligible for process isolation."""
    cls = type(adapter)
    mod = cls.__module__
    qual = cls.__qualname__
    if "<locals>" in qual or "." in qual or mod in {"__main__", "builtins"}:
        raise ValueError(
            f"Adapter class '{mod}:{qual}' is local or nested and cannot be imported in a "
            "fresh isolated worker process; use a module top-level EngineAdapter class."
        )
    return f"{mod}:{qual}"


def _load_adapter_from_spec(spec: str) -> EngineAdapter:
    mod_name, _, cls_name = spec.partition(":")
    if not mod_name or not cls_name:
        raise ValueError(f"Invalid adapter import spec: {spec!r}")
    module = importlib.import_module(mod_name)
    cls = getattr(module, cls_name)
    instance = cls()
    return instance


def _child_main(payload_path: Path) -> int:
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    write_lock = threading.Lock()

    def _emit_line(prefix: str, obj: dict[str, Any]) -> None:
        encoded = json.dumps(obj, ensure_ascii=True, separators=(",", ":"), default=str)
        with write_lock:
            sys.stdout.write(f"{prefix}{encoded}\n")
            sys.stdout.flush()

    cancel_flag = Path(str(payload["cancel_flag_path"]))
    artifacts_dir = Path(str(payload["artifacts_dir"]))
    lock_dir_raw = payload.get("lock_dir")
    locks = SessionLockManager(lock_dir=Path(str(lock_dir_raw)) if lock_dir_raw else None)

    remaining_timeout = float(payload["timeout_seconds"])
    deadline_monotonic = time.monotonic() + remaining_timeout

    adapter = _load_adapter_from_spec(str(payload["adapter_spec"]))
    request = ExecutionRequest.model_validate(payload["request"])
    adapter.validate_config(dict(request.options))

    def _on_event(event: EventSchemaV1) -> None:
        safe_ev = redact_event(event, sanitize_paths=True)
        _emit_line(_EVENT_PREFIX, safe_ev.model_dump(mode="json"))

    context = EngineContext(
        run_id=str(payload["run_id"]),
        trace_id=str(payload["trace_id"]),
        project_name=str(payload["project_name"]),
        environment=str(payload["environment"]),
        artifacts_dir=artifacts_dir,
        on_event=_on_event,
        session_locks=locks,
        deadline_monotonic=deadline_monotonic,
    )

    stop_watcher = threading.Event()

    def _watch_cancel_flag() -> None:
        while not stop_watcher.is_set():
            if cancel_flag.exists():
                context.trigger_cancel()
                return
            stop_watcher.wait(timeout=0.025)

    watcher = threading.Thread(target=_watch_cancel_flag, daemon=True)
    watcher.start()

    try:
        adapter.setup(context)
        context.check_cancelled()
        result: EngineResult = adapter.execute(request, context)
        safe_events = [
            redact_event(ev, sanitize_paths=True).model_dump(mode="json") for ev in result.events
        ]
        _emit_line(
            _RESULT_PREFIX,
            {
                "status": result.status.value,
                "exit_code": result.exit_code,
                "events": safe_events,
            },
        )
        return 0
    except BaseException as exc:
        _emit_line(
            _ERROR_PREFIX,
            {
                "error_type": type(exc).__name__,
                "message": redact_text(str(exc)) or type(exc).__name__,
            },
        )
        return 1
    finally:
        stop_watcher.set()
        watcher.join(timeout=0.5)
        with suppress(Exception):
            adapter.teardown(context)


def run_engine_in_isolated_process(
    *,
    adapter: EngineAdapter,
    request: ExecutionRequest,
    context: EngineContext,
    lock_dir: Path | None,
    deadline_monotonic: float,
    grace_seconds: float,
    record_event: Callable[[EventSchemaV1], None],
    record_stream_event: Callable[[EventSchemaV1], None],
    closed_event: threading.Event,
) -> tuple[RunStatus, list[EventSchemaV1], tuple[str, str] | None, bool, bool, str]:
    """Execute *adapter* inside a dedicated process group with OS process-tree hard kill.

    Returns ``(status, returned_events, error_tuple, timed_out, interrupted, termination_mode)``.
    """
    adapter_spec = resolve_adapter_import_spec(adapter)
    artifacts_dir = context.artifacts_dir
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    req_file = artifacts_dir / f".isolated_{request.run_id}_{adapter.metadata.name}.json"
    cancel_flag = artifacts_dir / f".isolated_{request.run_id}_{adapter.metadata.name}.cancel"
    if cancel_flag.exists():
        cancel_flag.unlink(missing_ok=True)

    payload = {
        "adapter_spec": adapter_spec,
        "engine_name": adapter.metadata.name,
        "project_name": context.project_name,
        "environment": context.environment,
        "run_id": context.run_id,
        "trace_id": context.trace_id,
        "artifacts_dir": str(artifacts_dir),
        "lock_dir": str(lock_dir) if lock_dir is not None else None,
        "cancel_flag_path": str(cancel_flag),
        "timeout_seconds": max(0.001, deadline_monotonic - time.monotonic()),
        "request": request.model_dump(mode="json"),
    }
    req_file.write_text(json.dumps(payload), encoding="utf-8")

    env = dict(os.environ)
    cwd_str = str(Path.cwd().resolve())
    path_entries: list[str] = [cwd_str]
    adapter_src = inspect.getsourcefile(type(adapter))
    if adapter_src:
        adapter_dir = str(Path(adapter_src).resolve().parent)
        if "site-packages" not in adapter_dir and adapter_dir not in path_entries:
            path_entries.append(adapter_dir)
    for entry in sys.path:
        if (
            entry
            and "site-packages" not in entry
            and entry not in path_entries
            and Path(entry).is_dir()
        ):
            path_entries.append(entry)
    existing_pp = env.get("PYTHONPATH", "")
    if existing_pp:
        path_entries.append(existing_pp)
    env["PYTHONPATH"] = os.pathsep.join(path_entries)

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(
        [sys.executable, "-m", "qamesh.core.execution.isolated_worker", str(req_file)],
        **popen_kwargs,
    )
    posix_pgid: int | None = None
    if sys.platform != "win32":
        with suppress(ProcessLookupError, PermissionError, OSError):
            posix_pgid = os.getpgid(proc.pid)

    result_payload: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None
    stderr_chunks: list[str] = []

    def _read_stdout() -> None:
        nonlocal result_payload, error_payload
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                if line.startswith(_EVENT_PREFIX):
                    raw_json = line[len(_EVENT_PREFIX) :].strip()
                    with suppress(Exception):
                        ev = EventSchemaV1.model_validate_json(raw_json)
                        record_stream_event(ev)
                elif line.startswith(_RESULT_PREFIX):
                    with suppress(Exception):
                        result_payload = json.loads(line[len(_RESULT_PREFIX) :].strip())
                elif line.startswith(_ERROR_PREFIX):
                    with suppress(Exception):
                        error_payload = json.loads(line[len(_ERROR_PREFIX) :].strip())
        finally:
            with suppress(Exception):
                proc.stdout.close()

    def _read_stderr() -> None:
        assert proc.stderr is not None
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                stderr_chunks.append(chunk)
        finally:
            with suppress(Exception):
                proc.stderr.close()

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_err = threading.Thread(target=_read_stderr, daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    interrupted = False
    hard_killed = False

    try:
        while proc.poll() is None:
            if time.monotonic() >= deadline_monotonic:
                timed_out = True
                break
            time.sleep(0.03)

        if timed_out:
            with suppress(OSError):
                cancel_flag.write_text("timeout", encoding="utf-8")
            grace_deadline = time.monotonic() + grace_seconds
            while proc.poll() is None and time.monotonic() < grace_deadline:
                time.sleep(0.03)
            if proc.poll() is None:
                hard_killed = True
                terminate_process_tree(proc, pgid=posix_pgid)
    except KeyboardInterrupt:
        interrupted = True
        with suppress(OSError):
            cancel_flag.write_text("interrupted", encoding="utf-8")
        grace_deadline = time.monotonic() + grace_seconds
        while proc.poll() is None and time.monotonic() < grace_deadline:
            time.sleep(0.03)
        if proc.poll() is None:
            hard_killed = True
            terminate_process_tree(proc, pgid=posix_pgid)
        raise
    finally:
        if proc.poll() is None:
            hard_killed = True
            terminate_process_tree(proc, pgid=posix_pgid)
        closed_event.set()
        context.mark_finalized()
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        with suppress(OSError):
            req_file.unlink(missing_ok=True)
        with suppress(OSError):
            cancel_flag.unlink(missing_ok=True)

    termination_mode = (
        "hard_process_tree_terminated"
        if hard_killed
        else ("cooperative_cancelled" if (timed_out or interrupted) else "normal")
    )

    if error_payload is not None and not timed_out:
        return (
            RunStatus.ERROR,
            [],
            (
                str(error_payload.get("error_type") or "WorkerProcessError"),
                str(error_payload.get("message") or "Isolated worker failed"),
            ),
            timed_out,
            interrupted,
            termination_mode,
        )

    returned_events: list[EventSchemaV1] = []
    if result_payload is not None:
        raw_evs = result_payload.get("events") or []
        for raw_ev in raw_evs:
            ev = EventSchemaV1.model_validate(raw_ev)
            record_event(ev)
            returned_events.append(ev)
        status_str = str(result_payload.get("status") or RunStatus.PASSED.value)
        return (
            RunStatus(status_str),
            returned_events,
            None,
            timed_out,
            interrupted,
            termination_mode,
        )

    rc = proc.returncode
    if not timed_out and rc not in (0, None):
        err_tail = redact_text("".join(stderr_chunks)[-1000:]).strip()
        return (
            RunStatus.ERROR,
            [],
            (
                "WorkerProcessCrashedError",
                err_tail or f"Isolated worker exited with code {rc}",
            ),
            timed_out,
            interrupted,
            termination_mode,
        )

    return (
        RunStatus.ERROR if timed_out else RunStatus.PASSED,
        [],
        None,
        timed_out,
        interrupted,
        termination_mode,
    )


if __name__ == "__main__":
    raise SystemExit(_child_main(Path(sys.argv[1])))
