"""Isolated OS subprocess worker enabling guaranteed hard termination of engines."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import importlib
import importlib.metadata
import inspect
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from qamesh.core.config.loader import redact_text
from qamesh.core.contracts.ai import ModelProviderAdapter, VisionAnalyzer
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineContext,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events.redaction import redact_event
from qamesh.core.events.schema_v1 import EventSchemaV1, RunStatus
from qamesh.core.execution.locks import SessionLockManager
from qamesh.core.execution.subprocess_utils import terminate_process_tree

_EVENT_PREFIX = "__QAMESH_EVENT__:"
_RESULT_PREFIX = "__QAMESH_RESULT__:"
_ERROR_PREFIX = "__QAMESH_ERROR__:"
_STATE_PREFIX = "__QAMESH_STATE__:"

PROCESS_CONTEXT_CAPABILITIES: dict[str, str] = {
    "run_metadata": "Transferred cleanly (run_id, trace_id, project_name, env, artifacts_dir).",
    "events": "Streamed via stdout IPC through redact_event(..., sanitize_paths=True).",
    "deadlines_and_timeouts": (
        "Enforced via monotonic child deadline + parent watchdog + grace + process-tree kill."
    ),
    "cancel_hooks": (
        "Supported in child setup()/execute(); parent pre-registered hooks rejected pre-flight."
    ),
    "session_locks": (
        "File-backed SessionLockManager supported cross-process; custom locks rejected."
    ),
    "shared_state": (
        "JSON-serializable values transferred both ways; live objects/connections fail pre-flight."
    ),
    "ai_providers": (
        "Reconstructed in child via entry points or top-level classes + safe JSON config."
    ),
}


class ProcessIsolationUnsupportedError(ValueError):
    """Raised pre-flight when an engine or EngineContext cannot run in process isolation."""


def _is_json_primitive_or_container(value: Any, *, path: str) -> None:
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ProcessIsolationUnsupportedError(
                f"Non-finite float in '{path}' cannot be transferred cleanly in process mode."
            )
        return
    if isinstance(value, (list, tuple)):
        items = cast(list[Any] | tuple[Any, ...], value)
        for idx, item in enumerate(items):
            _is_json_primitive_or_container(item, path=f"{path}[{idx}]")
        return
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        for key, item in mapping.items():
            if not isinstance(key, str):
                raise ProcessIsolationUnsupportedError(
                    f"Non-string dictionary key {key!r} at '{path}' cannot be serialized safely "
                    "to isolated worker JSON payload."
                )
            _is_json_primitive_or_container(item, path=f"{path}.{key}")
        return
    raise ProcessIsolationUnsupportedError(
        f"Non-serializable object of type '{type(value).__name__}' at '{path}' cannot cross "
        "an isolated process boundary."
    )


def serialize_json_safe_mapping(
    mapping: Mapping[str, Any],
    *,
    label: str,
) -> dict[str, Any]:
    """Validate strictly that *mapping* contains only JSON-safe values and return a copy."""
    _is_json_primitive_or_container(dict(mapping), path=label)
    encoded = json.dumps(dict(mapping), allow_nan=False)
    return cast(dict[str, Any], json.loads(encoded))


def extract_json_safe_updates(
    mapping: Mapping[Any, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Return ``(serializable_items, skipped_keys)`` without ever pickling arbitrary objects."""
    safe: dict[str, Any] = {}
    skipped: list[str] = []
    for key, value in mapping.items():
        if not isinstance(key, str):
            skipped.append(str(key))
            continue
        try:
            _is_json_primitive_or_container(value, path=f"shared_state.{key}")
            encoded = json.dumps(value, allow_nan=False)
            safe[key] = json.loads(encoded)
        except (ProcessIsolationUnsupportedError, TypeError, ValueError):
            skipped.append(key)
    return safe, skipped


def resolve_adapter_import_spec(adapter: EngineAdapter) -> str:
    """Return 'module:qualname' for top-level adapters eligible for process isolation."""
    cls = type(adapter)
    mod = cls.__module__
    qual = cls.__qualname__
    if "<locals>" in qual or "." in qual or mod in {"__main__", "builtins"}:
        raise ProcessIsolationUnsupportedError(
            f"Adapter class '{mod}:{qual}' is local or nested and cannot be imported in a "
            "fresh isolated worker process; use a module top-level EngineAdapter class."
        )
    return f"{mod}:{qual}"


def resolve_provider_import_spec(provider: ModelProviderAdapter | VisionAnalyzer) -> str:
    """Return 'module:qualname' for top-level stateless AI/vision providers."""
    cls = type(provider)
    mod = cls.__module__
    qual = cls.__qualname__
    if "<locals>" in qual or "." in qual or mod in {"__main__", "builtins"}:
        raise ProcessIsolationUnsupportedError(
            f"AI provider '{mod}:{qual}' is local or nested and cannot be reconstructed inside "
            "an isolated worker process; register a top-level class or entry point."
        )
    try:
        sig = inspect.signature(cls)
    except (TypeError, ValueError):
        sig = None
    if sig is not None:
        required_params = [
            p.name
            for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        ]
        if required_params:
            raise ProcessIsolationUnsupportedError(
                f"AI provider '{mod}:{qual}' requires constructor arguments "
                f"({', '.join(required_params)}) and cannot be constructed safely in process mode."
            )
    if hasattr(provider, "__dict__"):
        for attr_name, attr_val in vars(provider).items():
            if callable(attr_val) or isinstance(
                attr_val, (io.IOBase, socket.socket, ModelProviderAdapter, VisionAnalyzer)
            ):
                raise ProcessIsolationUnsupportedError(
                    f"AI provider '{mod}:{qual}' holds live non-serializable attribute "
                    f"'{attr_name}' ({type(attr_val).__name__}) and cannot execute in process mode."
                )
    return f"{mod}:{qual}"


def _entry_point_provider_names() -> set[str]:
    names: set[str] = set()
    for ep in importlib.metadata.entry_points(group="qamesh.providers"):
        names.add(ep.name)
    return names


def prepare_process_provider_specs(
    ai_providers: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Build JSON-safe provider reconstruction config without serializing live objects."""
    if not ai_providers:
        return {}, []

    ep_names = _entry_point_provider_names()
    specs: dict[str, dict[str, Any]] = {}
    extra_sys_paths: list[str] = []

    for prov_name, entry in ai_providers.items():
        if isinstance(entry, tuple):
            entry_tuple = cast(tuple[object, object], entry)
            if len(entry_tuple) != 2:
                raise ProcessIsolationUnsupportedError(
                    f"Invalid AI provider entry for '{prov_name}' in EngineContext.ai_providers."
                )
            prov_obj, opts_obj = entry_tuple
        else:
            prov_obj = entry
            opts_obj = {}

        if not isinstance(prov_obj, (ModelProviderAdapter, VisionAnalyzer)):
            raise ProcessIsolationUnsupportedError(
                f"Provider '{prov_name}' ({type(prov_obj).__name__}) does not satisfy "
                "ModelProviderAdapter/VisionAnalyzer and cannot cross process boundary."
            )
        if not isinstance(opts_obj, Mapping):
            raise ProcessIsolationUnsupportedError(
                f"Provider '{prov_name}' options must be a JSON-serializable mapping."
            )
        safe_opts = serialize_json_safe_mapping(
            cast(Mapping[str, Any], opts_obj),
            label=f"ai_providers['{prov_name}'].options",
        )

        import_spec: str | None = None
        try:
            import_spec = resolve_provider_import_spec(prov_obj)
        except ProcessIsolationUnsupportedError:
            if prov_name not in ep_names:
                raise

        if import_spec is not None:
            src_file = inspect.getsourcefile(type(prov_obj))
            if src_file:
                src_dir = str(Path(src_file).resolve().parent)
                if "site-packages" not in src_dir and src_dir not in extra_sys_paths:
                    extra_sys_paths.append(src_dir)

        specs[prov_name] = {
            "import_spec": import_spec,
            "options": safe_opts,
        }

    return specs, extra_sys_paths


def validate_process_isolation_request(
    *,
    adapter: EngineAdapter,
    request: ExecutionRequest,
    context: EngineContext | None = None,
    ai_providers: Mapping[str, Any] | None = None,
) -> tuple[str, dict[str, dict[str, Any]], dict[str, Any], list[str]]:
    """Verify pre-flight that *adapter*, *request*, and *context* satisfy process isolation."""
    if getattr(adapter, "supports_process_isolation", True) is False:
        raise ProcessIsolationUnsupportedError(
            f"Engine '{adapter.metadata.name}' declares supports_process_isolation=False "
            "and cannot execute in isolated process mode."
        )
    adapter_spec = resolve_adapter_import_spec(adapter)
    serialize_json_safe_mapping(request.options, label="request.options")

    effective_providers: Mapping[str, Any] = (
        ai_providers
        if ai_providers is not None
        else (context.ai_providers if context is not None else {})
    )
    provider_specs, provider_paths = prepare_process_provider_specs(effective_providers)

    shared_state_payload: dict[str, Any] = {}
    if context is not None:
        if context.has_cancel_hooks:
            raise ProcessIsolationUnsupportedError(
                "Parent context already has registered cancel callbacks; parent-side closures "
                "cannot execute across isolated process boundaries."
            )
        if context.session_locks is not None and not isinstance(
            context.session_locks, SessionLockManager
        ):
            raise ProcessIsolationUnsupportedError(
                f"Session lock implementation '{type(context.session_locks).__name__}' is not "
                "process-safe; isolated execution requires file-backed SessionLockManager."
            )
        shared_state_payload = serialize_json_safe_mapping(
            context.shared_state,
            label="shared_state",
        )

    return adapter_spec, provider_specs, shared_state_payload, provider_paths


def _is_windows() -> bool:
    """Return True when executing on a Windows host."""
    return sys.platform == "win32"


def _get_current_windows_sid() -> str | None:
    if not _is_windows():
        return None
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return None
        advapi32 = windll.advapi32
        kernel32 = windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.LPWSTR),
        ]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            return None
        try:
            needed = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
            if needed.value <= 0:
                return None
            buf = (ctypes.c_ubyte * needed.value)()
            if not advapi32.GetTokenInformation(token, 1, buf, needed, ctypes.byref(needed)):
                return None
            sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
            sid_str = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_str)):
                return None
            try:
                return str(sid_str.value) if sid_str.value else None
            finally:
                kernel32.LocalFree(sid_str)
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return None


def _restrict_windows_acl(path: Path, *, is_dir: bool) -> None:
    """Enforce fail-closed current-user-only Windows ACLs; never fall back to inheritance."""
    sid = _get_current_windows_sid()
    if not sid:
        raise PermissionError(
            f"Unable to resolve current Windows user SID to restrict ACL on '{path}'."
        )
    perm = f"*{sid}:(OI)(CI)F" if is_dir else f"*{sid}:F"
    creation_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", perm],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=5.0,
            creationflags=creation_no_window,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PermissionError(
            f"Failed to execute 'icacls' to restrict Windows ACL on '{path}': {exc}"
        ) from exc
    if res.returncode != 0:
        detail = redact_text((res.stderr or res.stdout or "").strip())
        suffix = f": {detail}" if detail else ""
        raise PermissionError(
            f"'icacls' failed with exit code {res.returncode} while restricting '{path}'{suffix}"
        )


def create_secure_worker_dir(*, prefix: str = "qamesh_worker_") -> Path:
    """Create a dedicated temporary worker directory restricted to the current user."""
    worker_dir = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        if _is_windows():
            _restrict_windows_acl(worker_dir, is_dir=True)
        else:
            os.chmod(worker_dir, stat.S_IRWXU)
    except BaseException:
        shutil.rmtree(worker_dir, ignore_errors=True)
        raise
    return worker_dir


def write_secure_worker_payload(
    worker_dir: Path,
    filename: str,
    payload: Mapping[str, Any],
) -> Path:
    """Write worker JSON payload with 0600 POSIX / current-user-only Windows permissions."""
    target = worker_dir / filename
    serialized = json.dumps(
        dict(payload),
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if _is_windows():
        fd = os.open(
            str(target),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        os.close(fd)
        try:
            _restrict_windows_acl(target, is_dir=False)
            with target.open("w", encoding="utf-8") as handle:
                handle.write(serialized)
        except BaseException:
            with suppress(OSError):
                target.unlink(missing_ok=True)
            raise
    else:
        fd = os.open(
            str(target),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            stat.S_IRUSR | stat.S_IWUSR,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        except BaseException:
            with suppress(OSError):
                target.unlink(missing_ok=True)
            raise
    return target


def _load_symbol_from_spec(spec: str) -> Any:
    mod_name, _, cls_name = spec.partition(":")
    if not mod_name or not cls_name:
        raise ValueError(f"Invalid import spec: {spec!r}")
    module = importlib.import_module(mod_name)
    return getattr(module, cls_name)


def _load_adapter_from_spec(spec: str) -> EngineAdapter:
    cls = _load_symbol_from_spec(spec)
    return cast(EngineAdapter, cls())


def _reconstruct_child_providers(
    provider_specs: Mapping[str, Any],
) -> dict[str, tuple[ModelProviderAdapter | VisionAnalyzer, dict[str, Any]]]:
    if not provider_specs:
        return {}
    from qamesh.core.plugins.registry import PluginRegistry

    reg = PluginRegistry()
    reg.load_entrypoint_plugins()

    resolved: dict[str, tuple[ModelProviderAdapter | VisionAnalyzer, dict[str, Any]]] = {}
    for prov_name, raw_spec in provider_specs.items():
        spec = cast(dict[str, Any], raw_spec)
        opts = dict(cast(dict[str, Any], spec.get("options") or {}))
        provider_obj: ModelProviderAdapter | VisionAnalyzer | None = None
        with suppress(Exception):
            provider_obj = reg.get_provider(prov_name)
        if provider_obj is None:
            import_spec = spec.get("import_spec")
            if isinstance(import_spec, str) and import_spec:
                cls = _load_symbol_from_spec(import_spec)
                candidate = cls()
                if not isinstance(candidate, (ModelProviderAdapter, VisionAnalyzer)):
                    raise TypeError(
                        f"Resolved provider '{prov_name}' does not implement "
                        "ModelProviderAdapter/VisionAnalyzer"
                    )
                provider_obj = candidate
        if provider_obj is None:
            raise RuntimeError(
                f"Enabled AI provider '{prov_name}' could not be resolved inside isolated worker."
            )
        provider_obj.validate_config(opts)
        resolved[prov_name] = (provider_obj, opts)
    return resolved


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

    initial_shared = dict(cast(dict[str, Any], payload.get("shared_state") or {}))
    child_providers = _reconstruct_child_providers(
        cast(dict[str, Any], payload.get("provider_specs") or {})
    )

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
        shared_state=initial_shared,
        ai_providers=child_providers,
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
        safe_state, skipped_keys = extract_json_safe_updates(context.shared_state)
        _emit_line(
            _STATE_PREFIX,
            {
                "shared_state": safe_state,
                "skipped_keys": skipped_keys,
            },
        )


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
    adapter_spec, provider_specs, shared_state_payload, provider_paths = (
        validate_process_isolation_request(
            adapter=adapter,
            request=request,
            context=context,
        )
    )

    artifacts_dir = context.artifacts_dir
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    worker_dir = create_secure_worker_dir(prefix=f"qamesh_w_{adapter.metadata.name}_")

    ipc_state: dict[str, dict[str, Any] | None] = {
        "result": None,
        "error": None,
        "state": None,
    }
    stderr_chunks: list[str] = []
    timed_out = False
    interrupted = False
    hard_killed = False
    proc: subprocess.Popen[str] | None = None
    posix_pgid: int | None = None
    t_out: threading.Thread | None = None
    t_err: threading.Thread | None = None

    try:
        cancel_flag = worker_dir / "cancel.flag"
        payload: dict[str, Any] = {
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
            "shared_state": shared_state_payload,
        }
        if provider_specs:
            payload["provider_specs"] = provider_specs

        req_file = write_secure_worker_payload(worker_dir, "request.json", payload)

        env = dict(os.environ)
        env.pop("QAMESH_APPROVAL_TOKEN", None)
        cwd_str = str(Path.cwd().resolve())
        path_entries: list[str] = [cwd_str]
        adapter_src = inspect.getsourcefile(type(adapter))
        if adapter_src:
            adapter_dir = str(Path(adapter_src).resolve().parent)
            if "site-packages" not in adapter_dir and adapter_dir not in path_entries:
                path_entries.append(adapter_dir)
        for pdir in provider_paths:
            if pdir not in path_entries:
                path_entries.append(pdir)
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
        if sys.platform != "win32":
            with suppress(ProcessLookupError, PermissionError, OSError):
                posix_pgid = os.getpgid(proc.pid)

        def _read_stdout() -> None:
            assert proc is not None and proc.stdout is not None
            try:
                for line in proc.stdout:
                    if line.startswith(_EVENT_PREFIX):
                        raw_json = line[len(_EVENT_PREFIX) :].strip()
                        with suppress(Exception):
                            ev = EventSchemaV1.model_validate_json(raw_json)
                            record_stream_event(ev)
                    elif line.startswith(_RESULT_PREFIX):
                        with suppress(Exception):
                            ipc_state["result"] = cast(
                                dict[str, Any], json.loads(line[len(_RESULT_PREFIX) :].strip())
                            )
                    elif line.startswith(_ERROR_PREFIX):
                        with suppress(Exception):
                            ipc_state["error"] = cast(
                                dict[str, Any], json.loads(line[len(_ERROR_PREFIX) :].strip())
                            )
                    elif line.startswith(_STATE_PREFIX):
                        with suppress(Exception):
                            ipc_state["state"] = cast(
                                dict[str, Any], json.loads(line[len(_STATE_PREFIX) :].strip())
                            )
            finally:
                with suppress(Exception):
                    proc.stdout.close()

        def _read_stderr() -> None:
            assert proc is not None and proc.stderr is not None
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

        while proc.poll() is None:
            if context.cancel_event.is_set():
                raise KeyboardInterrupt("Execution cancelled via SIGTERM or cancel_event")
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
        if proc is not None:
            cancel_flag = worker_dir / "cancel.flag"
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
        try:
            try:
                if proc is not None and proc.poll() is None:
                    hard_killed = True
                    terminate_process_tree(proc, pgid=posix_pgid)
                if t_out is not None and not interrupted:
                    t_out.join(timeout=1.0)
                if t_err is not None and not interrupted:
                    t_err.join(timeout=1.0)
            finally:
                closed_event.set()
                context.mark_finalized()
        finally:
            shutil.rmtree(worker_dir, ignore_errors=True)

    state_payload = ipc_state["state"]
    if state_payload is not None and isinstance(state_payload.get("shared_state"), dict):
        returned_state = cast(dict[str, Any], state_payload["shared_state"])
        skipped_keys_raw = state_payload.get("skipped_keys")
        skipped_keys = (
            [str(k) for k in cast(list[Any], skipped_keys_raw)]
            if isinstance(skipped_keys_raw, list)
            else []
        )
        context.shared_state.clear()
        context.shared_state.update(returned_state)
        if skipped_keys:
            context.shared_state["_non_serializable_child_state_keys"] = skipped_keys

    termination_mode = (
        "hard_process_tree_terminated"
        if hard_killed
        else ("cooperative_cancelled" if (timed_out or interrupted) else "normal")
    )

    error_payload = ipc_state["error"]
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
    result_payload = ipc_state["result"]
    if result_payload is not None:
        raw_evs = cast(list[Any], result_payload.get("events") or [])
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

    rc = proc.returncode if proc is not None else -1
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
