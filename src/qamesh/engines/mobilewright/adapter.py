"""Mobilewright engine adapter (native async mobilecli WebSocket RPC + TS bridge)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Coroutine
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from qamesh.core.config import redact_secrets
from qamesh.core.config.loader import redact_text
from qamesh.core.contracts.engine import (
    EngineAdapter,
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
)
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    ExecutionError,
    LayerType,
    RunStatus,
    new_span_id,
)
from qamesh.core.events.trace import (
    format_traceparent,
    format_tracestate,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.core.execution.locks import hold_session_lock
from qamesh.core.execution.subprocess_utils import terminate_process_tree
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.mobilewright.models import (
    MobileDeviceProfile,
    MobileScenarioSpec,
    MobilewrightEngineOptions,
)
from qamesh.engines.mobilewright.ts_bridge import run_mobilewright_ts_bridge
from qamesh.engines.mobilewright.ws_rpc import (
    MobileCLIRPCClient,
    MobileCLITransportError,
    expected_ws_accept,
)

_MOBILE_TS_CONFIGS: tuple[str, ...] = (
    "mobilewright.config.ts",
    "mobilewright.config.js",
    "mobilewright.config.mts",
    "mobilewright.config.mjs",
)


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:80] or "mobile_case"


def _resolve_device_profiles(opts: MobilewrightEngineOptions) -> list[MobileDeviceProfile]:
    if not opts.device_profiles:
        return [MobileDeviceProfile(name="default", platform="auto")]
    if not opts.target_profiles:
        return list(opts.device_profiles)
    by_name = {p.name: p for p in opts.device_profiles}
    selected: list[MobileDeviceProfile] = []
    for target in opts.target_profiles:
        if target not in by_name:
            raise ValueError(f"Unknown mobile target_profile '{target}'")
        selected.append(by_name[target])
    return selected


def _resolve_scenarios_for_profile(
    scenarios: list[MobileScenarioSpec],
    profile: MobileDeviceProfile,
    filters: tuple[str, ...],
) -> list[MobileScenarioSpec]:
    matched: list[MobileScenarioSpec] = []
    for scenario in scenarios:
        if scenario.device_profile is not None and scenario.device_profile != profile.name:
            continue
        if filters and not any(f.lower() in scenario.name.lower() for f in filters):
            continue
        matched.append(scenario)
    return matched


class MobilewrightEngineAdapter:
    """Dual-mode Mobilewright adapter for native mobilecli RPC and TS suites."""

    def __init__(self) -> None:
        self._setup_lock = threading.Lock()
        self._setup_depth = 0

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="mobile",
            version="0.1.0",
            layer=LayerType.MOBILE,
            description=(
                "Mobilewright engine adapter with native async WebSocket JSON-RPC client for "
                "mobilecli, optional TypeScript bridge, multi-device profiles, and SessionLock."
            ),
            capabilities=frozenset(
                {
                    EngineCapability.EXECUTE,
                    EngineCapability.DISCOVER,
                    EngineCapability.TRACING,
                    EngineCapability.SCREENSHOTS,
                }
            ),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        MobilewrightEngineOptions.model_validate(config)

    def setup(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth += 1
        context.shared_state["mobilewright_setup_ran"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        with self._setup_lock:
            if self._setup_depth <= 0:
                raise RuntimeError("MobilewrightEngineAdapter.execute called before setup()")

        opts = MobilewrightEngineOptions.model_validate(request.options)
        mode = self._resolve_mode(opts)
        if mode == "ts_bridge":
            ts_root = Path(opts.ts_project_dir).resolve() if opts.ts_project_dir else Path.cwd()
            with hold_session_lock(
                context.session_locks,
                f"mobile:ts:{ts_root}",
                context.run_id,
            ):
                return run_mobilewright_ts_bridge(opts, request, context)

        daemon_lock = (
            hold_session_lock(
                context.session_locks,
                f"mobile:ws:{opts.ws_url}",
                context.run_id,
            )
            if opts.auto_start_daemon
            else hold_session_lock(None, "", context.run_id)
        )
        events: list[EventSchemaV1] = []
        with daemon_lock:
            daemon_proc: subprocess.Popen[bytes] | None = None
            daemon_drain: threading.Thread | None = None
            daemon_chunks: list[bytes] = []
            daemon_unexpected_rc: int | None = None
            daemon_log_path: Path | None = None
            unregister_cancel = None
            if opts.auto_start_daemon:
                started_proc, daemon_drain, daemon_chunks = self._start_daemon_and_wait(
                    opts=opts,
                    context=context,
                )
                daemon_proc = started_proc
                unregister_cancel = context.register_cancel_hook(
                    lambda: terminate_process_tree(started_proc)
                )

            try:
                events = self._run_cancellable_coro(
                    context,
                    self._execute_native_matrix(
                        opts,
                        request,
                        context,
                        emitted_out=events,
                        daemon_proc=daemon_proc,
                        daemon_drain=daemon_drain,
                        daemon_chunks=daemon_chunks,
                    ),
                )
            except MobileCLITransportError as exc:
                if daemon_proc is not None and not context.cancel_event.is_set():
                    rc_now = daemon_proc.poll()
                    if rc_now is not None and rc_now != 0:
                        daemon_unexpected_rc = rc_now
                        raise RuntimeError(
                            f"mobilecli daemon terminated mid-execution with code {rc_now}: {exc}"
                        ) from exc
                raise
            finally:
                if unregister_cancel is not None:
                    unregister_cancel()
                if daemon_proc is not None:
                    if not context.cancel_event.is_set():
                        rc_now = daemon_proc.poll()
                        if rc_now is not None and rc_now != 0:
                            daemon_unexpected_rc = rc_now
                    terminate_process_tree(daemon_proc)
                if daemon_drain is not None:
                    daemon_drain.join(timeout=1.0)
                if daemon_chunks:
                    daemon_log_path = self._write_daemon_log(context.artifacts_dir, daemon_chunks)

            already_annotated = any(
                ev.error is not None and ev.error.error_type == "MobileCLIDaemonTerminatedError"
                for ev in events
            )
            if daemon_unexpected_rc is not None and not already_annotated:
                log_ref = (
                    EvidenceRef(
                        kind=EvidenceKind.LOG,
                        path=str(daemon_log_path),
                        media_type="text/plain",
                        sha256=compute_file_sha256(daemon_log_path),
                        description=(
                            f"mobilecli daemon stderr/stdout log (exit={daemon_unexpected_rc})"
                        ),
                    )
                    if daemon_log_path is not None and daemon_log_path.is_file()
                    else None
                )
                updated_events: list[EventSchemaV1] = []
                annotated_any = False
                for ev in events:
                    if ev.status != EventStatus.PASSED and ev.error is not None:
                        annotated_any = True
                        new_ev = ev.model_copy(
                            update={
                                "status": EventStatus.ERROR,
                                "error": ExecutionError(
                                    error_type="MobileCLIDaemonTerminatedError",
                                    message=(
                                        f"{ev.error.message} (mobilecli daemon terminated with "
                                        f"exit code {daemon_unexpected_rc})"
                                    ),
                                ),
                                "evidence": [
                                    *ev.evidence,
                                    *([log_ref] if log_ref is not None else []),
                                ],
                            }
                        )
                        updated_events.append(new_ev)
                    else:
                        updated_events.append(ev)
                if not annotated_any:
                    raise RuntimeError(
                        "mobilecli daemon terminated unexpectedly with exit code "
                        f"{daemon_unexpected_rc}"
                    )
                events = updated_events

        if any(e.status == EventStatus.ERROR for e in events):
            run_status = RunStatus.ERROR
            exit_code = 2
        elif any(e.status == EventStatus.FAILED for e in events):
            run_status = RunStatus.FAILED
            exit_code = 1
        else:
            run_status = RunStatus.PASSED
            exit_code = 0

        return EngineResult(
            engine_name="mobile",
            status=run_status,
            events=events,
            exit_code=exit_code,
            summary={
                "mode": "native",
                "ws_url": opts.ws_url,
                "events": len(events),
            },
        )

    @staticmethod
    def _run_cancellable_coro(
        context: EngineContext,
        coro: Coroutine[Any, Any, list[EventSchemaV1]],
    ) -> list[EventSchemaV1]:
        async def _runner() -> list[EventSchemaV1]:
            loop = asyncio.get_running_loop()
            current_task = asyncio.current_task()

            def _cancel_loop_task() -> None:
                if current_task is not None and not loop.is_closed():
                    with suppress(RuntimeError):
                        loop.call_soon_threadsafe(current_task.cancel)

            unregister = context.register_cancel_hook(_cancel_loop_task)
            try:
                return await coro
            except asyncio.CancelledError:
                context.check_cancelled()
                raise
            finally:
                unregister()

        return asyncio.run(_runner())

    @staticmethod
    def _drain_stream(stream: IO[bytes] | None, chunks: list[bytes]) -> None:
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

    @staticmethod
    def _write_daemon_log(artifacts_dir: Path, chunks: list[bytes]) -> Path | None:
        raw = b"".join(chunks).decode("utf-8", errors="replace")
        if not raw.strip():
            return None
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        log_path = artifacts_dir / "mobilecli-daemon.log"
        log_path.write_text(redact_text(raw), encoding="utf-8")
        return log_path

    @staticmethod
    def _probe_ws_handshake_detail(
        parsed: urllib.parse.ParseResult,
        host: str,
        port: int,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 0.25,
    ) -> tuple[bool, str]:
        """Perform an RFC-6455 HTTP 101 Upgrade probe and return (ready, diagnostic_reason)."""
        probe_timeout = max(0.05, min(float(timeout), 2.0))
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        host_header = f"{host}:{port}" if parsed.port else host
        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_header}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for h_name, h_val in (headers or {}).items():
            if "\r" in h_name or "\n" in h_name or "\r" in h_val or "\n" in h_val:
                return False, "invalid CR/LF characters in ws_headers"
            req_lines.append(f"{h_name}: {h_val}")
        req_lines.extend(["", ""])
        req = "\r\n".join(req_lines).encode("latin-1")

        raw_sock: socket.socket | None = None
        buf = bytearray()
        try:
            raw_sock = socket.create_connection((host, port), timeout=probe_timeout)
            sock: socket.socket = raw_sock
            if parsed.scheme == "wss":
                sock = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=host)
            sock.settimeout(probe_timeout)
            sock.sendall(req)
            while b"\r\n\r\n" not in buf and len(buf) < 8192:
                chunk = sock.recv(1024)
                if not chunk:
                    if not buf:
                        return False, "empty connection close before HTTP 101 handshake"
                    return False, "incomplete HTTP headers before connection closed"
                buf.extend(chunk)
            if b"\r\n\r\n" not in buf:
                return False, "HTTP response header exceeded 8 KiB probe limit"

            header_block = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1", errors="replace")
            lines = header_block.split("\r\n")
            status_line = (lines[0] if lines else "").strip()
            parts = status_line.split()
            if len(parts) < 2 or not parts[0].upper().startswith("HTTP/") or parts[1] != "101":
                return (
                    False,
                    f"unexpected HTTP response '{status_line or 'empty'}' at endpoint '{path}' "
                    "(expected 101 Switching Protocols)",
                )

            resp_headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, _, v = line.partition(":")
                    resp_headers[k.strip().lower()] = v.strip()

            if resp_headers.get("upgrade", "").lower() != "websocket":
                return (
                    False,
                    f"missing or invalid Upgrade header for WebSocket endpoint '{path}'",
                )
            conn_tokens = {
                tok.strip().lower() for tok in resp_headers.get("connection", "").split(",")
            }
            if "upgrade" not in conn_tokens:
                return (
                    False,
                    f"missing 'Upgrade' in Connection header for WebSocket endpoint '{path}'",
                )
            if resp_headers.get("sec-websocket-accept") != expected_ws_accept(key):
                return False, "invalid Sec-WebSocket-Accept digest in WebSocket handshake"
            return True, "ok"
        except TimeoutError:
            return False, f"WebSocket handshake probe timed out after {probe_timeout:.2f}s"
        except ConnectionRefusedError:
            return False, "connection refused"
        except ConnectionResetError:
            return False, "connection reset before WebSocket handshake"
        except ConnectionAbortedError:
            return False, "connection aborted before WebSocket handshake"
        except BrokenPipeError:
            return False, "broken pipe before WebSocket handshake"
        except (OSError, ssl.SSLError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
        finally:
            if raw_sock is not None:
                with suppress(OSError):
                    raw_sock.close()

    @classmethod
    def _probe_ws_handshake(
        cls,
        parsed: urllib.parse.ParseResult,
        host: str,
        port: int,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 0.25,
    ) -> bool:
        ready, _ = cls._probe_ws_handshake_detail(
            parsed,
            host,
            port,
            headers=headers,
            timeout=timeout,
        )
        return ready

    def _start_daemon_and_wait(
        self,
        *,
        opts: MobilewrightEngineOptions,
        context: EngineContext,
    ) -> tuple[subprocess.Popen[bytes], threading.Thread, list[bytes]]:
        parsed = urllib.parse.urlparse(opts.ws_url)
        host = parsed.hostname
        if not host:
            raise ValueError(f"Invalid mobilecli WebSocket URL '{opts.ws_url}': missing hostname")
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)

        daemon_cmd = [opts.mobilecli_binary, *opts.daemon_args]
        if sys.platform == "win32":
            daemon_proc = subprocess.Popen(
                daemon_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        else:
            daemon_proc = subprocess.Popen(
                daemon_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        chunks: list[bytes] = []
        drain_thread = threading.Thread(
            target=self._drain_stream,
            args=(daemon_proc.stdout, chunks),
            daemon=True,
        )
        drain_thread.start()

        max_wait = context.remaining_timeout(min(opts.rpc_timeout_seconds, 10.0))
        effective_wait = (
            max(0.1, max_wait) if max_wait is not None else min(opts.rpc_timeout_seconds, 10.0)
        )
        ready_deadline = time.monotonic() + effective_wait
        delay = 0.05
        last_reason = "no probe completed"

        while True:
            try:
                context.check_cancelled()
            except Exception:
                terminate_process_tree(daemon_proc)
                drain_thread.join(timeout=1.0)
                self._write_daemon_log(context.artifacts_dir, chunks)
                raise

            rc = daemon_proc.poll()
            if rc is not None:
                drain_thread.join(timeout=1.0)
                log_path = self._write_daemon_log(context.artifacts_dir, chunks)
                tail = redact_text(b"".join(chunks).decode("utf-8", errors="replace")[-1000:])
                log_hint = f" (log: {log_path})" if log_path is not None else ""
                raise RuntimeError(
                    f"mobilecli daemon exited prematurely with code {rc}{log_hint}"
                    + (f": {tail}" if tail.strip() else "")
                )

            rem_before = max(0.05, ready_deadline - time.monotonic())
            ready, reason = self._probe_ws_handshake_detail(
                parsed,
                host,
                port,
                headers=opts.ws_headers,
                timeout=min(0.25, rem_before),
            )
            if ready:
                return daemon_proc, drain_thread, chunks
            last_reason = reason

            remaining = ready_deadline - time.monotonic()
            if remaining <= 0.0:
                terminate_process_tree(daemon_proc)
                drain_thread.join(timeout=1.0)
                log_path = self._write_daemon_log(context.artifacts_dir, chunks)
                log_hint = f" (log: {log_path})" if log_path is not None else ""
                raise TimeoutError(
                    f"mobilecli daemon did not become ready at '{redact_text(opts.ws_url)}' "
                    f"({host}:{port}) before its {effective_wait:.2f}s readiness deadline "
                    f"(last probe: {redact_text(last_reason)}){log_hint}"
                )

            time.sleep(min(delay, remaining))
            delay = min(0.5, delay * 2.0)

    def _resolve_mode(self, opts: MobilewrightEngineOptions) -> str:
        if opts.mode != "auto":
            return opts.mode
        if opts.ts_command or opts.mobilewright_config or opts.ts_project_dir:
            return "ts_bridge"
        if not opts.scenarios:
            for name in _MOBILE_TS_CONFIGS:
                if (Path.cwd() / name).is_file():
                    return "ts_bridge"
        return "native"

    async def _execute_native_matrix(
        self,
        opts: MobilewrightEngineOptions,
        request: ExecutionRequest,
        context: EngineContext,
        *,
        emitted_out: list[EventSchemaV1] | None = None,
        daemon_proc: subprocess.Popen[bytes] | None = None,
        daemon_drain: threading.Thread | None = None,
        daemon_chunks: list[bytes] | None = None,
    ) -> list[EventSchemaV1]:
        profiles = _resolve_device_profiles(opts)
        events = emitted_out if emitted_out is not None else []

        rpc_rem = context.remaining_timeout(opts.rpc_timeout_seconds)
        effective_rpc_timeout = (
            max(0.1, rpc_rem) if rpc_rem is not None else opts.rpc_timeout_seconds
        )
        async with MobileCLIRPCClient(
            opts.ws_url,
            headers=opts.ws_headers,
            timeout_seconds=effective_rpc_timeout,
        ) as client:
            if not opts.scenarios:
                with hold_session_lock(
                    context.session_locks,
                    f"mobile:ws:{opts.ws_url}",
                    context.run_id,
                ):
                    inv_ev = await self._run_device_inventory_check(
                        client, opts, profiles, request, context
                    )
                    context.emit(inv_ev)
                    events.append(inv_ev)
                return events

            for profile in profiles:
                context.check_cancelled()
                matched = _resolve_scenarios_for_profile(
                    opts.scenarios,
                    profile,
                    request.test_filters,
                )
                if not matched:
                    continue

                lock_resource = f"mobile:{profile.platform}:{profile.device_id or profile.name}"
                with hold_session_lock(
                    context.session_locks,
                    lock_resource,
                    context.run_id,
                ):
                    for scenario in matched:
                        context.check_cancelled()
                        ev = await self._run_single_scenario(
                            client=client,
                            opts=opts,
                            profile=profile,
                            scenario=scenario,
                            request=request,
                            context=context,
                        )
                        if (
                            ev.error is not None
                            and ev.error.error_type in {"MobileCLITransportError", "TimeoutError"}
                            and daemon_proc is not None
                            and not context.cancel_event.is_set()
                        ):
                            with suppress(subprocess.TimeoutExpired):
                                daemon_proc.wait(timeout=0.5)
                            daemon_rc = daemon_proc.poll()
                            if daemon_rc is not None and daemon_rc != 0:
                                if daemon_drain is not None:
                                    daemon_drain.join(timeout=1.0)
                                log_path = (
                                    self._write_daemon_log(context.artifacts_dir, daemon_chunks)
                                    if daemon_chunks is not None
                                    else None
                                )
                                log_refs: list[EvidenceRef] = []
                                if log_path is not None and log_path.is_file():
                                    log_refs.append(
                                        EvidenceRef(
                                            kind=EvidenceKind.LOG,
                                            path=str(log_path),
                                            media_type="text/plain",
                                            sha256=compute_file_sha256(log_path),
                                            description=(
                                                "mobilecli daemon stderr/stdout log "
                                                f"(exit={daemon_rc})"
                                            ),
                                        )
                                    )
                                ev = ev.model_copy(
                                    update={
                                        "status": EventStatus.ERROR,
                                        "error": ExecutionError(
                                            error_type="MobileCLIDaemonTerminatedError",
                                            message=(
                                                f"{ev.error.message} (mobilecli daemon terminated "
                                                f"with exit code {daemon_rc})"
                                            ),
                                        ),
                                        "evidence": [*ev.evidence, *log_refs],
                                    }
                                )
                        context.emit(ev)
                        events.append(ev)

        return events

    async def _run_device_inventory_check(
        self,
        client: MobileCLIRPCClient,
        opts: MobilewrightEngineOptions,
        profiles: list[MobileDeviceProfile],
        request: ExecutionRequest,
        context: EngineContext,
    ) -> EventSchemaV1:
        started_at = datetime.now(UTC)
        span_id = new_span_id()
        traceparent = (
            format_traceparent(request.trace_id, span_id) if opts.propagate_traceparent else None
        )
        try:
            devices = await client.list_devices()
        except MobileCLITransportError as exc:
            rem_left = context.remaining_timeout()
            if isinstance(exc.__cause__, TimeoutError) or (
                rem_left is not None and rem_left <= 0.0
            ):
                raise TimeoutError(str(exc)) from exc
            raise
        ended_at = datetime.now(UTC)

        artifacts_root = context.artifacts_dir
        artifacts_root.mkdir(parents=True, exist_ok=True)
        inventory_path = artifacts_root / "device-inventory.json"
        inventory_path.write_text(
            json.dumps(redact_secrets({"devices": devices}), indent=2, default=str),
            encoding="utf-8",
        )
        return EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=span_id,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name=request.suite_name,
            test_case="mobilecli_device_discovery",
            status=EventStatus.PASSED,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            device_info=profiles[0].to_device_info() if profiles else {},
            metrics={"devices_discovered": float(len(devices))},
            evidence=[
                EvidenceRef(
                    kind=EvidenceKind.LOG,
                    path=str(inventory_path),
                    media_type="application/json",
                    sha256=compute_file_sha256(inventory_path),
                    description="Discovered mobilecli devices",
                )
            ],
            tags=["mobilewright", "discovery"],
            metadata={
                "mode": "native",
                "traceparent": traceparent,
                "devices_discovered": len(devices),
            },
        )

    async def _run_single_scenario(
        self,
        *,
        client: MobileCLIRPCClient,
        opts: MobilewrightEngineOptions,
        profile: MobileDeviceProfile,
        scenario: MobileScenarioSpec,
        request: ExecutionRequest,
        context: EngineContext,
    ) -> EventSchemaV1:
        started_at = datetime.now(UTC)
        span_id = new_span_id()
        traceparent = (
            format_traceparent(request.trace_id, span_id) if opts.propagate_traceparent else None
        )
        tracestate = format_tracestate(request.run_id)

        case_slug = _safe_slug(f"{scenario.name}_{profile.name}")
        artifacts_root = context.artifacts_dir / case_slug
        artifacts_root.mkdir(parents=True, exist_ok=True)

        step_records: list[dict[str, Any]] = []
        correlated_traceparents: list[str] = []
        evidence_refs: list[EvidenceRef] = []
        status = EventStatus.PASSED
        error: ExecutionError | None = None
        session_id: str | None = None
        device_info = profile.to_device_info()
        transport_broken = False

        try:
            session_info = await client.start_session(
                profile,
                app_id=scenario.app_id,
                traceparent=traceparent,
                tracestate=tracestate,
            )
            session_id = str(session_info.get("session_id") or "default")
            if isinstance(session_info.get("device_info"), dict):
                device_info = {**device_info, **session_info["device_info"]}

            for idx, action in enumerate(scenario.actions):
                context.check_cancelled()
                effective_action_ms = action.timeout_ms or opts.action_timeout_ms
                rem_ms = context.remaining_timeout(effective_action_ms / 1000.0)
                if rem_ms is not None:
                    effective_action_ms = max(1, round(rem_ms * 1000.0))
                bounded_action = (
                    action
                    if action.timeout_ms == effective_action_ms
                    else action.model_copy(update={"timeout_ms": effective_action_ms})
                )
                if bounded_action.action == "screenshot":
                    shot_bytes = await client.capture_screenshot(session_id)
                    if shot_bytes is not None:
                        shot_name = _safe_slug(bounded_action.name or f"step_{idx + 1}")
                        shot_path = artifacts_root / f"{shot_name}.png"
                        shot_path.write_bytes(shot_bytes)
                        evidence_refs.append(
                            EvidenceRef(
                                kind=EvidenceKind.SCREENSHOT,
                                path=str(shot_path),
                                media_type="image/png",
                                sha256=compute_file_sha256(shot_path),
                                description=(
                                    f"Mobile screenshot ({bounded_action.name or shot_name})"
                                ),
                            )
                        )
                    step_records.append({"step": idx + 1, "action": "screenshot", "ok": True})
                    continue

                res = await client.execute_action(
                    session_id,
                    bounded_action,
                    traceparent=traceparent,
                    tracestate=tracestate,
                )
                step_records.append(
                    {"step": idx + 1, "action": bounded_action.action, "response": res}
                )
                echoed_tp = res.get("traceparent")
                if isinstance(echoed_tp, str) and echoed_tp:
                    correlated_traceparents.append(echoed_tp)
        except (TimeoutError, InterruptedError, asyncio.CancelledError):
            transport_broken = True
            raise
        except MobileCLITransportError as exc:
            transport_broken = True
            rem_left = context.remaining_timeout()
            if isinstance(exc.__cause__, TimeoutError) or (
                rem_left is not None and rem_left <= 0.0
            ):
                raise TimeoutError(str(exc)) from exc
            status = EventStatus.FAILED
            error = ExecutionError(
                error_type=type(exc).__name__,
                message=redact_text(str(exc)) or "Mobile scenario step failed",
            )
        except Exception as exc:
            status = EventStatus.FAILED
            error = ExecutionError(
                error_type=type(exc).__name__,
                message=redact_text(str(exc)) or "Mobile scenario step failed",
            )
        finally:
            if (
                session_id is not None
                and not transport_broken
                and not context.cancel_event.is_set()
                and not context.is_finalized
            ):
                cleanup_timeout = min(opts.rpc_timeout_seconds, 2.0)
                need_shot = opts.capture_screenshot == "always" or (
                    opts.capture_screenshot == "on_failure" and status != EventStatus.PASSED
                )
                if need_shot:
                    with suppress(Exception):
                        shot_bytes = await client.capture_screenshot(
                            session_id, timeout_seconds=cleanup_timeout
                        )
                        if shot_bytes is not None:
                            final_shot = artifacts_root / "final.png"
                            final_shot.write_bytes(shot_bytes)
                            evidence_refs.append(
                                EvidenceRef(
                                    kind=EvidenceKind.SCREENSHOT,
                                    path=str(final_shot),
                                    media_type="image/png",
                                    sha256=compute_file_sha256(final_shot),
                                    description="Final mobile screen state",
                                )
                            )
                if opts.capture_ui_tree:
                    with suppress(Exception):
                        ui_tree = await client.get_ui_tree(
                            session_id, timeout_seconds=cleanup_timeout
                        )
                        if ui_tree is not None:
                            tree_path = artifacts_root / "ui-tree.json"
                            tree_path.write_text(
                                json.dumps(redact_secrets(ui_tree), indent=2, default=str),
                                encoding="utf-8",
                            )
                            evidence_refs.append(
                                EvidenceRef(
                                    kind=EvidenceKind.ACCESSIBILITY_TREE,
                                    path=str(tree_path),
                                    media_type="application/json",
                                    sha256=compute_file_sha256(tree_path),
                                    description="Mobile UI hierarchy tree",
                                )
                            )
                await client.end_session(session_id)

        ended_at = datetime.now(UTC)
        log_path = artifacts_root / "mobile-steps.json"
        log_path.write_text(
            json.dumps(redact_secrets({"steps": step_records}), indent=2, default=str),
            encoding="utf-8",
        )
        evidence_refs.append(
            EvidenceRef(
                kind=EvidenceKind.LOG,
                path=str(log_path),
                media_type="application/json",
                sha256=compute_file_sha256(log_path),
                description="Redacted Mobilewright JSON-RPC step log",
            )
        )

        test_case = (
            f"{scenario.name} [{profile.name}]"
            if len(opts.device_profiles) > 1 or profile.name != "default"
            else scenario.name
        )
        return EventSchemaV1(
            run_id=request.run_id,
            trace_id=request.trace_id,
            span_id=span_id,
            engine_name="mobile",
            layer=LayerType.MOBILE,
            suite_name=request.suite_name,
            test_case=test_case,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            environment=request.environment,
            device_info=device_info,
            metrics={"step_count": float(len(step_records))},
            evidence=evidence_refs,
            error=error,
            tags=scenario.tags or ["mobilewright", profile.platform],
            metadata={
                "mode": "native",
                "profile_name": profile.name,
                "traceparent": traceparent,
                "correlated_traceparents": correlated_traceparents,
            },
        )

    def teardown(self, context: EngineContext) -> None:
        with self._setup_lock:
            self._setup_depth = max(0, self._setup_depth - 1)
        context.shared_state["mobilewright_teardown_ran"] = True


class MobilewrightEnginePlugin:
    """Built-in pluggy plugin exposing MobilewrightEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [MobilewrightEngineAdapter()]
