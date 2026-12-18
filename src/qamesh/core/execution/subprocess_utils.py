"""Managed cross-platform subprocess execution with cancellation and process-tree kill."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import IO, Any

from qamesh.core.contracts.engine import EngineContext


def is_pid_alive(pid: int) -> bool:
    """Return True if *pid* refers to an active OS process (cross-platform)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        process_query_limited_info = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_info, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return False
            return int(exit_code.value) == still_active
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def terminate_process_tree(
    proc: subprocess.Popen[Any],
    *,
    grace_seconds: float = 1.5,
    pgid: int | None = None,
) -> None:
    """Terminate *proc* and any child processes cleanly across Windows and POSIX."""
    proc_exited = proc.poll() is not None
    if proc_exited and pgid is None:
        return

    if sys.platform == "win32":
        if proc_exited:
            return
        with suppress(Exception):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=3.0,
            )
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=grace_seconds)
            except Exception:
                with suppress(Exception):
                    proc.kill()
        return

    target_pgid = pgid
    if target_pgid is None and not proc_exited:
        with suppress(ProcessLookupError, PermissionError, OSError):
            target_pgid = os.getpgid(proc.pid)

    if target_pgid is not None:
        try:
            os.killpg(target_pgid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except Exception:
            with suppress(Exception):
                if proc.poll() is None:
                    proc.kill()
            return
        try:
            deadline = time.monotonic() + grace_seconds
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(target_pgid, signal.SIGKILL)
        return

    if not proc_exited:
        with suppress(Exception):
            proc.kill()


def _drain_stream(stream: IO[str] | None, chunks: list[str]) -> None:
    if stream is None:
        return
    try:
        while True:
            data = stream.read(4096)
            if not data:
                break
            chunks.append(data)
    except Exception:
        pass
    finally:
        with suppress(Exception):
            stream.close()


def run_managed_subprocess(
    cmd: Sequence[str],
    *,
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float | None = None,
    context: EngineContext | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a subprocess with pipe-safe streaming, tree kill, timeout, and cancel support."""
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if cwd is not None:
        popen_kwargs["cwd"] = str(cwd)
    if env is not None:
        popen_kwargs["env"] = dict(env)

    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    if context is not None:
        context.check_cancelled()
    started_at = time.monotonic()
    proc: subprocess.Popen[str] = subprocess.Popen(list(cmd), **popen_kwargs)
    posix_pgid: int | None = None
    if sys.platform != "win32":
        with suppress(ProcessLookupError, PermissionError, OSError):
            posix_pgid = os.getpgid(proc.pid)

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    t_out = threading.Thread(target=_drain_stream, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_drain_stream, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    cancel_triggered_by_hook = threading.Event()
    terminate_guard = threading.Lock()

    def _safe_terminate() -> None:
        with terminate_guard:
            terminate_process_tree(proc, pgid=posix_pgid)

    def _on_cancel() -> None:
        cancel_triggered_by_hook.set()
        _safe_terminate()

    unregister = context.register_cancel_hook(_on_cancel) if context is not None else None

    deadline: float | None = None
    if context is not None and context.deadline_monotonic is not None:
        deadline = (
            min(context.deadline_monotonic, started_at + timeout_seconds)
            if timeout_seconds is not None
            else context.deadline_monotonic
        )
    elif timeout_seconds is not None:
        deadline = started_at + timeout_seconds

    def _is_deadline_expired() -> bool:
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            return True
        return (
            context is not None
            and context.deadline_monotonic is not None
            and now >= context.deadline_monotonic
        )

    def _effective_timeout_used() -> float:
        if deadline is not None:
            return round(max(0.0, deadline - started_at), 3)
        return float(timeout_seconds or 0.0)

    try:
        while True:
            if cancel_triggered_by_hook.is_set() or (
                context is not None and context.cancel_event.is_set()
            ):
                _safe_terminate()
                t_out.join(timeout=1.0)
                t_err.join(timeout=1.0)
                if _is_deadline_expired():
                    raise subprocess.TimeoutExpired(
                        cmd=list(cmd),
                        timeout=_effective_timeout_used(),
                        output="".join(stdout_chunks),
                        stderr="".join(stderr_chunks),
                    )
                raise InterruptedError(f"Subprocess '{cmd[0]}' cancelled")

            if deadline is not None and time.monotonic() >= deadline and proc.poll() is None:
                _safe_terminate()
                t_out.join(timeout=1.0)
                t_err.join(timeout=1.0)
                raise subprocess.TimeoutExpired(
                    cmd=list(cmd),
                    timeout=_effective_timeout_used(),
                    output="".join(stdout_chunks),
                    stderr="".join(stderr_chunks),
                )

            rc = proc.poll()
            if (
                rc is not None
                and not cancel_triggered_by_hook.is_set()
                and not (context is not None and context.cancel_event.is_set())
            ):
                t_out.join(timeout=2.0)
                t_err.join(timeout=2.0)
                return subprocess.CompletedProcess(
                    args=list(cmd),
                    returncode=rc,
                    stdout="".join(stdout_chunks),
                    stderr="".join(stderr_chunks),
                )

            time.sleep(0.05)
    finally:
        if unregister is not None:
            unregister()
        cancelled_or_expired = (
            cancel_triggered_by_hook.is_set()
            or (context is not None and context.cancel_event.is_set())
            or _is_deadline_expired()
        )
        if proc.poll() is None or (posix_pgid is not None and cancelled_or_expired):
            _safe_terminate()
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
