"""Regression suite for post-push review remediations (REM-017 through REM-021)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from qamesh.core.config import (
    ExecutionConfig,
    ProviderInstanceConfig,
    QAMeshConfig,
    StorageConfig,
)
from qamesh.core.contracts import (
    EngineCapability,
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
    LLMCompletionRequest,
    LLMCompletionResponse,
    ProviderMetadata,
)
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    LayerType,
    RunStatus,
    new_span_id,
)
from qamesh.core.execution import (
    ExecutionRunner,
    ExecutionRunnerError,
    PermissionDeniedError,
    ProcessIsolationUnsupportedError,
)
from qamesh.core.execution.isolated_worker import (
    create_secure_worker_dir,
    validate_process_isolation_request,
    write_secure_worker_payload,
)
from qamesh.core.plugins import PluginRegistry
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.core.storage import SQLiteStore

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


# ---------------------------------------------------------------------------
# Module top-level adapters & providers eligible for process isolation
# ---------------------------------------------------------------------------


class TopLevelStateAdapterA:
    """First engine reading/writing JSON-safe shared_state across lifecycle hooks."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="iso_state_a",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Writes shared_state in setup/execute/teardown",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        context.shared_state["a_setup"] = True

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        context.shared_state["a_exec"] = request.options.get("tag", "alpha")
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="state_a_case",
                    status=EventStatus.PASSED,
                    environment=request.environment,
                    metadata={"seen_setup": bool(context.shared_state.get("a_setup"))},
                )
            ],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        context.shared_state["a_teardown"] = True


class TopLevelStateAdapterB:
    """Second engine reading shared_state produced by A and testing child-local handles."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="iso_state_b",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Reads shared_state from A",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        summary = {
            "a_setup": context.shared_state.get("a_setup"),
            "a_exec": context.shared_state.get("a_exec"),
            "a_teardown": context.shared_state.get("a_teardown"),
        }
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="state_b_case",
                    status=EventStatus.PASSED,
                    environment=request.environment,
                    metadata=summary,
                )
            ],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        _ = context


class TopLevelStateDeleterB:
    """Second engine deleting keys added by A, modifying a key, and adding its own key."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="iso_state_deleter_b",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Deletes and updates shared_state keys from A",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        removed_exec = context.shared_state.pop("a_exec", "__missing__")
        context.shared_state["a_setup"] = "modified-by-b"
        context.shared_state["b_added"] = "present-from-b"
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="state_deleter_b_case",
                    status=EventStatus.PASSED,
                    environment=request.environment,
                    metadata={"removed_a_exec": removed_exec},
                )
            ],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        context.shared_state.pop("a_teardown", None)


class TopLevelStateVerifierC:
    """Third engine inspecting final shared_state after upstream additions/deletions."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="iso_state_verifier_c",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Confirms upstream shared_state deletions and additions",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        non_json_keys = context.shared_state.get("_non_serializable_child_state_keys")
        summary: dict[str, Any] = {
            "has_a_exec": "a_exec" in context.shared_state,
            "has_a_teardown": "a_teardown" in context.shared_state,
            "has_a_setup": "a_setup" in context.shared_state,
            "has_child_only_lock": "child_only_lock" in context.shared_state,
            "a_setup": context.shared_state.get("a_setup"),
            "b_added": context.shared_state.get("b_added"),
            "child_json_ok": context.shared_state.get("child_json_ok"),
            "non_serializable_keys": (
                list(non_json_keys) if isinstance(non_json_keys, list) else []
            ),
            "keys": sorted(str(k) for k in context.shared_state),
        }
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="state_verifier_c_case",
                    status=EventStatus.PASSED,
                    environment=request.environment,
                    metadata=summary,
                )
            ],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        _ = context


class TopLevelCancelHookAdapter:
    """Cooperative child adapter verifying register_cancel_hook and live on_event in child."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="iso_cancel_hook",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Registers child cancel hook & emits streamed event",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        hook_file = Path(str(request.options["hook_marker"]))

        def _on_cancel() -> None:
            hook_file.write_text("child_hook_fired", encoding="utf-8")

        unreg = context.register_cancel_hook(_on_cancel)
        try:
            context.emit(
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="streamed_before_cancel",
                    status=EventStatus.PASSED,
                    environment=request.environment,
                )
            )
            context.cancel_event.wait(timeout=10.0)
            context.check_cancelled()
            return EngineResult(engine_name=self.metadata.name, status=RunStatus.PASSED, events=[])
        finally:
            unreg()

    def teardown(self, context: EngineContext) -> None:
        _ = context


class TopLevelNonJSONChildHandleAdapter:
    """Stores an internal unserializable socket/handle inside child-only shared_state."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="iso_child_handle",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Verifies non-JSON child shared_state is never pickled",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        context.shared_state["serializable_key"] = "ok-123"
        context.shared_state["internal_lock"] = threading.Lock()

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="child_handle_case",
                    status=EventStatus.PASSED,
                    environment=request.environment,
                )
            ],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        context.shared_state.pop("internal_lock", None)
        context.shared_state["teardown_seen"] = True


class TopLevelRetainedNonJSONChildAdapter:
    """Deletes a parent key and retains non-JSON objects in child shared_state past teardown."""

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="iso_retained_child_lock",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Verifies non-serializable child objects are not pickled or stale-merged",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        context.shared_state.pop("a_exec", None)
        # Replacing a serializable key with a non-JSON lock must drop the stale parent value.
        context.shared_state["a_setup"] = threading.Lock()
        context.shared_state["child_only_lock"] = threading.Lock()
        context.shared_state["child_json_ok"] = "preserved"

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        _ = context
        return EngineResult(
            engine_name=self.metadata.name,
            status=RunStatus.PASSED,
            events=[
                EventSchemaV1(
                    run_id=request.run_id,
                    trace_id=request.trace_id,
                    span_id=new_span_id(),
                    engine_name=self.metadata.name,
                    layer=self.metadata.layer,
                    suite_name=request.suite_name,
                    test_case="retained_child_lock_case",
                    status=EventStatus.PASSED,
                    environment=request.environment,
                )
            ],
            exit_code=0,
        )

    def teardown(self, context: EngineContext) -> None:
        _ = context


class TopLevelNoProcessAdapter:
    """Adapter explicitly declaring it does not support OS process isolation."""

    supports_process_isolation = False

    @property
    def metadata(self) -> EngineMetadata:
        return EngineMetadata(
            name="no_process_iso",
            version="1.0.0",
            layer=LayerType.CORE,
            description="Requires thread-mode only",
            capabilities=frozenset({EngineCapability.EXECUTE}),
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def setup(self, context: EngineContext) -> None:
        _ = context

    def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
        return EngineResult(engine_name=self.metadata.name, status=RunStatus.PASSED, events=[])

    def teardown(self, context: EngineContext) -> None:
        _ = context


class TopLevelStatelessLLM:
    """Top-level stateless ModelProviderAdapter safely reconstructed in isolated children."""

    @property
    def metadata(self) -> ProviderMetadata:
        return ProviderMetadata(
            name="top_llm",
            version="1.0.0",
            provider_type="llm",
            description="Stateless top-level test LLM provider",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def complete(
        self,
        request: LLMCompletionRequest,
        *,
        config: dict[str, Any] | None = None,
    ) -> LLMCompletionResponse:
        model_name = str((config or {}).get("model") or request.model or "top-model")
        return LLMCompletionResponse(
            text=json.dumps(
                {
                    "score": 0.91,
                    "passed": True,
                    "reason": f"graded by pid={os.getpid()} model={model_name}",
                }
            ),
            provider_name=self.metadata.name,
            model=model_name,
        )


class TopLevelStatefulLLMWithLiveConn:
    """Provider holding a live non-serializable socket that must fail pre-flight in process mode."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

    def close(self) -> None:
        self._sock.close()

    @property
    def metadata(self) -> ProviderMetadata:
        return ProviderMetadata(
            name="live_conn_llm",
            version="1.0.0",
            provider_type="llm",
            description="Holds live socket attribute",
        )

    def validate_config(self, config: dict[str, Any]) -> None:
        _ = config

    def complete(
        self,
        request: LLMCompletionRequest,
        *,
        config: dict[str, Any] | None = None,
    ) -> LLMCompletionResponse:
        _ = config
        return LLMCompletionResponse(text="ok", provider_name="live_conn_llm", model="m")


def _cfg(
    tmp_path: Path,
    *,
    worker_isolation: str = "thread",
    providers: dict[str, ProviderInstanceConfig] | None = None,
    cancel_grace_seconds: float = 0.5,
) -> QAMeshConfig:
    return QAMeshConfig(
        project_name="rem-017-021",
        environment="test",
        storage=StorageConfig(sqlite_path=tmp_path / "rem.db"),
        execution=ExecutionConfig(
            artifacts_dir=tmp_path / "artifacts",
            worker_isolation=worker_isolation,  # type: ignore[arg-type]
            cancel_grace_seconds=cancel_grace_seconds,
        ),
        providers=providers or {},
    )


def _registry_with(
    *, engines: list[Any] | None = None, providers: list[Any] | None = None
) -> PluginRegistry:
    reg = PluginRegistry()

    class _Plug:
        @hookimpl
        def qamesh_register_engines(self) -> list[Any]:
            return list(engines or [])

        @hookimpl
        def qamesh_register_providers(self) -> list[Any]:
            return list(providers or [])

    reg.register_plugin(_Plug(), name="test_rem_plug")
    return reg


# ---------------------------------------------------------------------------
# REM-017 — Process-isolated EngineContext parity
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("mode", ["thread", "process"])
def test_rem017_shared_state_and_ai_provider_parity_across_modes(
    tmp_path: Path,
    mode: str,
) -> None:
    cfg = _cfg(
        tmp_path,
        worker_isolation=mode,
        providers={
            "top_llm": ProviderInstanceConfig(
                enabled=True,
                model="top-model",
                options={"temperature": 0.0},
            )
        },
    )
    reg = _registry_with(
        engines=[TopLevelStateAdapterA(), TopLevelStateAdapterB()],
        providers=[TopLevelStatelessLLM()],
    )
    from qamesh.engines.evals import EvalsEnginePlugin

    reg.register_plugin(EvalsEnginePlugin(), name="evals")
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=reg, store=store)

    try:
        run, events = runner.run(
            engines=["iso_state_a", "iso_state_b", "evals"],
            timeout_seconds=30.0,
            engine_options_override={
                "iso_state_a": {"tag": "cross-engine-tag"},
                "evals": {
                    "mode": "llm_provider",
                    "ai_provider": "top_llm",
                    "cases": [
                        {
                            "name": "parity_eval_case",
                            "prompt": "What does QAMesh ensure?",
                            "actual_output": "Deterministic traced execution across adapters.",
                            "expected_output": "Deterministic traced execution.",
                            "min_score": 0.7,
                        }
                    ],
                },
            },
        )
        assert run.status == RunStatus.PASSED
        assert len(events) == 3

        by_case = {ev.test_case: ev for ev in events}
        assert by_case["state_a_case"].metadata["seen_setup"] is True
        assert by_case["state_b_case"].metadata == {
            "a_setup": True,
            "a_exec": "cross-engine-tag",
            "a_teardown": True,
        }
        eval_ev = by_case["parity_eval_case"]
        assert eval_ev.status == EventStatus.PASSED
        assert eval_ev.metrics["eval_score"] == pytest.approx(0.91)
        assert eval_ev.metadata["evaluation_mode"] == "llm_provider"
    finally:
        store.close()


@pytest.mark.integration
def test_rem017_child_hooks_on_event_and_nonserializable_child_handle(tmp_path: Path) -> None:
    hook_marker = tmp_path / "hook.txt"
    cfg = _cfg(tmp_path, worker_isolation="process", cancel_grace_seconds=2.5)
    reg = _registry_with(
        engines=[TopLevelCancelHookAdapter(), TopLevelNonJSONChildHandleAdapter()],
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=reg, store=store)

    try:
        # 1. Cooperative cancel hook + streaming event inside isolated child
        run1, events1 = runner.run(
            engines=["iso_cancel_hook"],
            timeout_seconds=4.5,
            engine_options_override={"iso_cancel_hook": {"hook_marker": str(hook_marker)}},
        )
        assert run1.status == RunStatus.ERROR
        assert run1.metadata["termination_modes"]["iso_cancel_hook"] == "cooperative_cancelled"
        assert hook_marker.read_text(encoding="utf-8") == "child_hook_fired"
        assert any(ev.test_case == "streamed_before_cancel" for ev in events1)

        # 2. Child internal non-JSON shared_state (Lock) never fails serialization or leaks
        run2, events2 = runner.run(engines=["iso_child_handle"], timeout_seconds=15.0)
        assert run2.status == RunStatus.PASSED
        assert len(events2) == 1
    finally:
        store.close()


@pytest.mark.integration
def test_rem017_preflight_rejects_unsupported_process_capabilities(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, worker_isolation="process")
    store = SQLiteStore(cfg.storage.sqlite_path)

    # 1. Adapter explicitly opting out of process isolation
    r_optout = ExecutionRunner(
        config=cfg,
        registry=_registry_with(engines=[TopLevelNoProcessAdapter()]),
        store=store,
    )
    with pytest.raises(ExecutionRunnerError, match="supports_process_isolation=False"):
        r_optout.run(engines=["no_process_iso"])

    # 2. Local (<locals>) AI provider cannot be reconstructed in child process
    class _LocalLLM:
        @property
        def metadata(self) -> ProviderMetadata:
            return ProviderMetadata(name="local_llm", version="1.0.0", description="local")

        def validate_config(self, config: dict[str, Any]) -> None:
            _ = config

        def complete(
            self,
            request: LLMCompletionRequest,
            *,
            config: dict[str, Any] | None = None,
        ) -> LLMCompletionResponse:
            _ = (request, config)
            return LLMCompletionResponse(text="x", provider_name="local_llm", model="m")

    cfg_local_llm = _cfg(
        tmp_path,
        worker_isolation="process",
        providers={"local_llm": ProviderInstanceConfig(enabled=True)},
    )
    r_local_prov = ExecutionRunner(
        config=cfg_local_llm,
        registry=_registry_with(engines=[TopLevelStateAdapterA()], providers=[_LocalLLM()]),
        store=store,
    )
    with pytest.raises(ExecutionRunnerError, match="local or nested"):
        r_local_prov.run(engines=["iso_state_a"])

    # 3. Provider holding live socket fails pre-flight without pickling
    live_prov = TopLevelStatefulLLMWithLiveConn()
    try:
        cfg_live_prov = _cfg(
            tmp_path,
            worker_isolation="process",
            providers={"live_conn_llm": ProviderInstanceConfig(enabled=True)},
        )
        r_live = ExecutionRunner(
            config=cfg_live_prov,
            registry=_registry_with(engines=[TopLevelStateAdapterA()], providers=[live_prov]),
            store=store,
        )
        with pytest.raises(ExecutionRunnerError, match="live non-serializable attribute"):
            r_live.run(engines=["iso_state_a"])
    finally:
        live_prov.close()

    # 4. Custom non-SessionLockManager lock fails pre-flight
    class _InMemLock:
        def acquire(self, resource_id: str, owner_id: str) -> None:
            _ = (resource_id, owner_id)

        def release(self, resource_id: str, owner_id: str) -> None:
            _ = (resource_id, owner_id)

        def current_owner(self, resource_id: str) -> str | None:
            _ = resource_id
            return None

        @contextmanager
        def hold(self, resource_id: str, owner_id: str) -> Any:
            _ = (resource_id, owner_id)
            yield

    r_mem_lock = ExecutionRunner(
        config=cfg,
        registry=_registry_with(engines=[TopLevelStateAdapterA()]),
        store=store,
        session_locks=_InMemLock(),  # type: ignore[arg-type]
    )
    with pytest.raises(ExecutionRunnerError, match="SessionLockManager"):
        r_mem_lock.run(engines=["iso_state_a"])

    # 5. Direct pre-flight checks for non-JSON shared_state and pre-registered parent cancel hooks
    ctx = EngineContext(
        run_id="r_chk",
        trace_id="a" * 32,
        project_name="p",
        environment="test",
        artifacts_dir=tmp_path / "artifacts",
        shared_state={"bad_lock": threading.Lock()},
    )
    req = ExecutionRequest(run_id="r_chk", trace_id="a" * 32)
    with pytest.raises(ProcessIsolationUnsupportedError, match="Non-serializable"):
        validate_process_isolation_request(
            adapter=TopLevelStateAdapterA(),
            request=req,
            context=ctx,
        )

    ctx_hook = EngineContext(
        run_id="r_chk2",
        trace_id="a" * 32,
        project_name="p",
        environment="test",
        artifacts_dir=tmp_path / "artifacts",
    )
    ctx_hook.register_cancel_hook(lambda: None)
    with pytest.raises(ProcessIsolationUnsupportedError, match="cancel callbacks"):
        validate_process_isolation_request(
            adapter=TopLevelStateAdapterA(),
            request=req,
            context=ctx_hook,
        )
    store.close()


# ---------------------------------------------------------------------------
# REM-018 — Secure isolated worker request files
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_rem018_request_file_permissions_cleanup_and_secret_hygiene(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Verify restrictive permissions on dedicated worker dir + request payload file
    worker_dir = create_secure_worker_dir(prefix="qamesh_test_acl_")
    try:
        req_file = write_secure_worker_payload(
            worker_dir,
            "request.json",
            {"secret_header": "Bearer rem018-token-xyz"},
        )
        assert req_file.is_file()
        if sys.platform == "win32":
            acl_res = subprocess.run(
                ["icacls", str(req_file)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert acl_res.returncode == 0
            acl_text = acl_res.stdout
            assert "Everyone" not in acl_text
            assert "BUILTIN\\Users" not in acl_text
            assert "Authenticated Users" not in acl_text
            user = os.environ.get("USERNAME", "").strip()
            if user:
                assert user.lower() in acl_text.lower()
            assert "(F)" in acl_text
        else:
            assert stat.S_IMODE(os.stat(worker_dir).st_mode) == 0o700
            assert stat.S_IMODE(os.stat(req_file).st_mode) == 0o600
    finally:
        for child in worker_dir.glob("*"):
            child.unlink(missing_ok=True)
        worker_dir.rmdir()

    # 2. Verify Popen failure cleans up worker directory and request file immediately
    cfg = _cfg(tmp_path, worker_isolation="process")
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(
        config=cfg,
        registry=_registry_with(engines=[TopLevelStateAdapterA()]),
        store=store,
    )

    real_popen = subprocess.Popen
    seen_req_paths: list[Path] = []

    def _failing_popen(cmd: list[str], **kwargs: Any) -> Any:
        if any("qamesh.core.execution.isolated_worker" in str(arg) for arg in cmd):
            seen_req_paths.append(Path(cmd[-1]))
            raise OSError("simulated process spawn failure")
        return real_popen(cmd, **kwargs)

    try:
        with (
            patch(
                "qamesh.core.execution.isolated_worker.subprocess.Popen",
                side_effect=_failing_popen,
            ),
            pytest.raises(OSError, match="simulated process spawn failure"),
        ):
            runner.run(engines=["iso_state_a"])
        assert len(seen_req_paths) == 1
        failed_req = seen_req_paths[0]
        assert not failed_req.exists()
        assert not failed_req.parent.exists()

        # 3. Verify normal run strips QAMESH_APPROVAL_TOKEN, puts zero temp files in artifacts_dir,
        # and leaves zero temp worker directories after completion/timeout.
        monkeypatch.setenv("QAMESH_APPROVAL_TOKEN", "top-approval-secret-999")
        captured_payloads: list[dict[str, Any]] = []
        captured_envs: list[dict[str, str]] = []
        captured_dirs: list[Path] = []

        def _inspecting_popen(cmd: list[str], **kwargs: Any) -> Any:
            if any("qamesh.core.execution.isolated_worker" in str(arg) for arg in cmd):
                req_p = Path(cmd[-1])
                captured_dirs.append(req_p.parent)
                captured_payloads.append(json.loads(req_p.read_text(encoding="utf-8")))
                captured_envs.append(dict(kwargs.get("env") or {}))
            return real_popen(cmd, **kwargs)

        with patch(
            "qamesh.core.execution.isolated_worker.subprocess.Popen", side_effect=_inspecting_popen
        ):
            run_ok, _ = runner.run(
                engines=["iso_state_a"],
                timeout_seconds=20.0,
                engine_options_override={"iso_state_a": {"tag": "safe-tag"}},
            )
        assert run_ok.status == RunStatus.PASSED
        assert len(captured_dirs) == 1
        # Dedicated worker dir outside artifacts_dir, removed after finish
        assert not str(captured_dirs[0]).startswith(str(cfg.execution.artifacts_dir))
        assert not captured_dirs[0].exists()
        assert "QAMESH_APPROVAL_TOKEN" not in captured_envs[0]
        dumped_payload = json.dumps(captured_payloads[0])
        assert "top-approval-secret-999" not in dumped_payload
        assert list(cfg.execution.artifacts_dir.rglob("*.isolated*")) == []
        assert list(cfg.execution.artifacts_dir.rglob("request.json")) == []

        from qamesh.core.reporting import build_standalone_html_from_store

        html_out = build_standalone_html_from_store(store=store, run_id=run_ok.run_id)
        assert "top-approval-secret-999" not in html_out
        assert "qamesh_w_" not in html_out

        # Timeout run also cleans up its dedicated worker dir completely
        before_temp = {p.name for p in Path(tempfile.gettempdir()).glob("qamesh_w_*")}
        hook_marker = tmp_path / "hook_rem018.txt"
        reg_cancel = _registry_with(engines=[TopLevelCancelHookAdapter()])
        runner_cancel = ExecutionRunner(config=cfg, registry=reg_cancel, store=store)
        run_to, _ = runner_cancel.run(
            engines=["iso_cancel_hook"],
            timeout_seconds=1.2,
            engine_options_override={"iso_cancel_hook": {"hook_marker": str(hook_marker)}},
        )
        assert run_to.status == RunStatus.ERROR
        after_temp = {p.name for p in Path(tempfile.gettempdir()).glob("qamesh_w_*")}
        assert after_temp == before_temp

        # KeyboardInterrupt during isolated monitoring also terminates and cleans up temp dir
        real_sleep = time.sleep
        sleep_calls = [0]

        def _interrupt_sleep(sec: float) -> None:
            sleep_calls[0] += 1
            if sleep_calls[0] == 1:
                raise KeyboardInterrupt("simulated user ctrl-c")
            real_sleep(sec)

        with (
            patch("qamesh.core.execution.isolated_worker.time.sleep", side_effect=_interrupt_sleep),
            pytest.raises(KeyboardInterrupt),
        ):
            runner_cancel.run(
                engines=["iso_cancel_hook"],
                timeout_seconds=10.0,
                engine_options_override={"iso_cancel_hook": {"hook_marker": str(hook_marker)}},
            )
        after_int_temp = {p.name for p in Path(tempfile.gettempdir()).glob("qamesh_w_*")}
        assert after_int_temp == before_temp

        # Nested KeyboardInterrupt during termination cleanup still deletes temp worker dir
        def _always_interrupt_sleep(_sec: float) -> None:
            raise KeyboardInterrupt("nested ctrl-c during teardown")

        with (
            patch(
                "qamesh.core.execution.isolated_worker.time.sleep",
                side_effect=_always_interrupt_sleep,
            ),
            pytest.raises(KeyboardInterrupt),
        ):
            runner_cancel.run(
                engines=["iso_cancel_hook"],
                timeout_seconds=10.0,
                engine_options_override={"iso_cancel_hook": {"hook_marker": str(hook_marker)}},
            )
        after_nested_temp = {p.name for p in Path(tempfile.gettempdir()).glob("qamesh_w_*")}
        assert after_nested_temp == before_temp
    finally:
        store.close()


# ---------------------------------------------------------------------------
# REM-019 — Approval identity provenance accuracy
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_rem019_approval_identity_provenance_honesty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typer.testing import CliRunner

    from qamesh.cli.app import app
    from qamesh.engines.explore import HealingProposal, apply_or_update_healing_proposal

    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    test_file = tests_dir / "test_checkout.py"
    test_file.write_text('page.locator("#old-btn").click()\n', encoding="utf-8")

    prop = HealingProposal(
        proposal_id="hp_rem019_1",
        target_step_index=1,
        target_test="tests/test_checkout.py",
        original_selector="#old-btn",
        proposed_selector='[data-testid="new-btn"]',
        confidence=0.96,
        strategy="data_testid",
        rationale="Stable testid",
        patch_diff="- #old-btn\n+ [data-testid='new-btn']",
    )

    # 1. QAMESH_APPROVER is host-env asserted (NEVER verified=True)
    p1 = tmp_path / "p1.json"
    p1.write_text(json.dumps({"healing_proposals": [prop.model_dump(mode="json")]}))
    monkeypatch.setenv("QAMESH_APPROVAL_TOKEN", "rem019-secret")
    monkeypatch.setenv("QAMESH_APPROVER", "qa.bot@ci-host")

    env_res = apply_or_update_healing_proposal(
        proposal_file=p1,
        root_dir=tmp_path,
        proposal_id="hp_rem019_1",
        approval_token="rem019-secret",
        channel="mcp",
        actor="spoofed@evil",
    )
    assert env_res["approved_by"] == "qa.bot@ci-host"
    assert env_res["approved_identity_verified"] is False
    assert env_res["approved_identity_source"] == "host_env"
    assert env_res["approved_identity_assurance"] == "host_env_asserted"
    assert env_res["claimed_approver"] == "spoofed@evil"

    # Mutating approved_identity_assurance after review breaks digest verification
    doc = json.loads(p1.read_text(encoding="utf-8"))
    doc["healing_proposals"][0]["approved_identity_assurance"] = "independently_authenticated"
    p1.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(PermissionDeniedError, match="integrity check failed"):
        apply_or_update_healing_proposal(
            proposal_file=p1,
            root_dir=tmp_path,
            proposal_id="hp_rem019_1",
            target_file=test_file,
            apply_patch=True,
            approval_token="rem019-secret",
            channel="mcp",
        )

    # 2. Interactive CLI prefers trusted OS kernel/Win32 facility over spoofed USER/USERNAME
    p2 = tmp_path / "p2.json"
    p2.write_text(json.dumps({"healing_proposals": [prop.model_dump(mode="json")]}))
    monkeypatch.delenv("QAMESH_APPROVER", raising=False)
    monkeypatch.delenv("QAMESH_APPROVAL_TOKEN", raising=False)
    monkeypatch.setenv("USER", "spoofed_env_user")
    monkeypatch.setenv("USERNAME", "spoofed_env_user")

    cli_runner = CliRunner()
    res_cli = cli_runner.invoke(
        app,
        [
            "explore",
            "approve",
            str(p2),
            "--proposal-id",
            "hp_rem019_1",
            "--root",
            str(tmp_path),
            "--json",
        ],
        input="y\n",
    )
    assert res_cli.exit_code == 0, res_cli.output
    cli_payload = json.loads(res_cli.stdout[res_cli.stdout.index("{") :])
    assert cli_payload["approved_channel"] == "cli:interactive"
    assert cli_payload["approved_identity_verified"] is False
    if cli_payload["approved_identity_source"] == "os_kernel_interactive":
        assert "spoofed_env_user" not in str(cli_payload["approved_by"])
        assert cli_payload["approved_identity_assurance"] == "host_os_session"
    else:
        assert cli_payload["approved_identity_assurance"] == "host_env_asserted"

    # 3. Fallback when kernel facility returns None marks os_env_interactive + host_env_asserted
    p3 = tmp_path / "p3.json"
    p3.write_text(json.dumps({"healing_proposals": [prop.model_dump(mode="json")]}))
    with patch("qamesh.core.execution.approval._get_kernel_os_username", return_value=None):
        res_fallback = cli_runner.invoke(
            app,
            [
                "explore",
                "approve",
                str(p3),
                "--proposal-id",
                "hp_rem019_1",
                "--root",
                str(tmp_path),
                "--json",
            ],
            input="y\n",
        )
    assert res_fallback.exit_code == 0, res_fallback.output
    fb_payload = json.loads(res_fallback.stdout[res_fallback.stdout.index("{") :])
    assert fb_payload["approved_identity_verified"] is False
    assert fb_payload["approved_identity_source"] == "os_env_interactive"
    assert fb_payload["approved_identity_assurance"] == "host_env_asserted"
    assert str(fb_payload["approved_by"]).startswith("spoofed_env_user@")


# ---------------------------------------------------------------------------
# REM-020 — Controlled Native Mobilewright RPC Integration Coverage
# ---------------------------------------------------------------------------


def _run_controlled_ws_rpc_server(mode: str) -> tuple[str, threading.Event, Any]:
    """Spin up a configurable local RFC-6455 JSON-RPC 2.0 server in a daemon thread."""
    from qamesh.engines.mobilewright.ws_rpc import (
        build_ws_frame,
        expected_ws_accept,
        read_ws_frame,
    )

    url_holder: list[str] = []
    ready = threading.Event()
    calls: list[dict[str, Any]] = []
    stop_holder: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    async def _serve() -> None:
        stop_ev = asyncio.Event()
        stop_holder.append((asyncio.get_running_loop(), stop_ev))

        async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                raw_headers = await reader.readuntil(b"\r\n\r\n")
                hdrs: dict[str, str] = {}
                for line in raw_headers.decode("latin-1").split("\r\n")[1:]:
                    if ":" in line:
                        k, _, v = line.partition(":")
                        hdrs[k.strip().lower()] = v.strip()

                if mode == "bad_status_200":
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                    await writer.drain()
                    return
                if mode == "missing_upgrade":
                    accept = expected_ws_accept(hdrs["sec-websocket-key"])
                    writer.write(
                        (
                            "HTTP/1.1 101 Switching Protocols\r\n"
                            "Connection: Upgrade\r\n"
                            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                        ).encode("latin-1")
                    )
                    await writer.drain()
                    return
                if mode == "bad_accept":
                    writer.write(
                        (
                            "HTTP/1.1 101 Switching Protocols\r\n"
                            "Upgrade: websocket\r\n"
                            "Connection: Upgrade\r\n"
                            "Sec-WebSocket-Accept: invalid_digest==\r\n\r\n"
                        ).encode("latin-1")
                    )
                    await writer.drain()
                    return

                accept = expected_ws_accept(hdrs["sec-websocket-key"])
                writer.write(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("latin-1")
                )
                await writer.drain()

                while True:
                    _, opcode, payload = await read_ws_frame(reader)
                    if opcode == 0x8:
                        writer.write(build_ws_frame(0x8, b"", masked=False))
                        await writer.drain()
                        break
                    if opcode == 0x9:
                        writer.write(build_ws_frame(0xA, payload, masked=False))
                        await writer.drain()
                        continue
                    if opcode != 0x1:
                        continue
                    req = json.loads(payload.decode("utf-8"))
                    req_id = req["id"]
                    method = req["method"]
                    params = req.get("params") or {}
                    calls.append({"method": method, "params": params, "headers": dict(hdrs)})

                    if mode == "hang_action" and method == "action.execute":
                        await asyncio.sleep(30.0)
                        return
                    if mode == "drop_mid_action" and method == "action.execute":
                        writer.close()
                        return

                    if method == "device.list":
                        result: Any = {"devices": [{"id": "native-emu-1", "platform": "android"}]}
                    elif method == "session.start":
                        result = {
                            "session_id": "sess-native-1",
                            "device_info": {"os_version": "15"},
                        }
                    elif method == "action.execute":
                        result = {"ok": True, "traceparent": params.get("traceparent")}
                    elif method == "device.screenshot":
                        result = {"png_base64": base64.b64encode(_PNG_1X1).decode("ascii")}
                    elif method == "device.ui_tree":
                        result = {"root": {"tag": "ViewGroup", "children": []}}
                    elif method == "session.end":
                        result = {"closed": True}
                    else:
                        result = {}

                    writer.write(
                        build_ws_frame(
                            0x1,
                            json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}).encode(
                                "utf-8"
                            ),
                            masked=False,
                        )
                    )
                    await writer.drain()
            except Exception:
                pass
            finally:
                with suppress(Exception):
                    writer.close()

        server = await asyncio.start_server(_handler, "127.0.0.1", 0)
        sock = server.sockets[0]
        port = int(sock.getsockname()[1])
        url_holder.append(f"ws://127.0.0.1:{port}/rpc")
        ready.set()
        async with server:
            await stop_ev.wait()

    thread = threading.Thread(target=lambda: asyncio.run(_serve()), daemon=True)
    thread.start()
    assert ready.wait(timeout=5.0)
    return url_holder[0], ready, (calls, stop_holder, thread)


def _stop_ws_server(ctrl: tuple[list[dict[str, Any]], list[Any], threading.Thread]) -> None:
    _, stop_holder, thread = ctrl
    if stop_holder:
        loop, ev = stop_holder[0]
        loop.call_soon_threadsafe(ev.set)
    thread.join(timeout=3.0)


@pytest.mark.integration
def test_rem020_native_mobilewright_rpc_protocol_lifecycle_and_failures(tmp_path: Path) -> None:
    from qamesh.engines.mobilewright import (
        MobileCLIRPCClient,
        MobileCLITransportError,
        MobilewrightEnginePlugin,
    )

    # 1. Invalid handshakes rejected cleanly by MobileCLIRPCClient
    for bad_mode, expected_msg in [
        ("bad_status_200", "200"),
        ("missing_upgrade", "Upgrade"),
        ("bad_accept", "Sec-WebSocket-Accept"),
    ]:
        bad_url, _, bad_ctrl = _run_controlled_ws_rpc_server(bad_mode)
        try:

            async def _try_connect(url: str = bad_url) -> None:
                async with MobileCLIRPCClient(url, timeout_seconds=1.5):
                    pass

            with pytest.raises(MobileCLITransportError, match=expected_msg):
                asyncio.run(_try_connect())
        finally:
            _stop_ws_server(bad_ctrl)

    # CR/LF injection in custom ws_headers rejected
    async def _try_crlf() -> None:
        async with MobileCLIRPCClient(
            "ws://127.0.0.1:1/rpc",
            headers={"X-Custom": "ok\r\nInjected: bad"},
            timeout_seconds=1.0,
        ):
            pass

    with pytest.raises(MobileCLITransportError, match="CR/LF"):
        asyncio.run(_try_crlf())

    cfg = _cfg(tmp_path)
    reg = PluginRegistry()
    reg.register_plugin(MobilewrightEnginePlugin(), name="mobile")
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=reg, store=store)

    # 2. Successful native RPC handshake + full session/action/screenshot/ui_tree request lifecycle
    ok_url, _, ok_ctrl = _run_controlled_ws_rpc_server("ok")
    try:
        run_ok, ev_ok = runner.run(
            engines=["mobile"],
            timeout_seconds=20.0,
            engine_options_override={
                "mobile": {
                    "mode": "native",
                    "ws_url": ok_url,
                    "auto_start_daemon": False,
                    "ws_headers": {"X-RPC-Client": "qamesh-test"},
                    "capture_screenshot": "always",
                    "capture_ui_tree": True,
                    "device_profiles": [{"name": "android_15", "platform": "android"}],
                    "scenarios": [
                        {
                            "name": "native_checkout",
                            "actions": [
                                {"action": "tap", "selector": "#buy-now"},
                                {"action": "screenshot", "name": "after_tap"},
                            ],
                        }
                    ],
                }
            },
        )
        assert run_ok.status == RunStatus.PASSED
        assert len(ev_ok) == 1
        methods_called = [c["method"] for c in ok_ctrl[0]]
        assert methods_called == [
            "session.start",
            "action.execute",
            "device.screenshot",
            "device.screenshot",
            "device.ui_tree",
            "session.end",
        ]
        assert ok_ctrl[0][0]["headers"].get("x-rpc-client") == "qamesh-test"

        # 3. RPC timeout fails within bounded rpc_timeout_seconds (no 15-35s cleanup stall)
        hang_url, _, hang_ctrl = _run_controlled_ws_rpc_server("hang_action")
        try:
            t0 = time.monotonic()
            run_to, ev_to = runner.run(
                engines=["mobile"],
                timeout_seconds=20.0,
                engine_options_override={
                    "mobile": {
                        "mode": "native",
                        "ws_url": hang_url,
                        "auto_start_daemon": False,
                        "rpc_timeout_seconds": 0.4,
                        "action_timeout_ms": 400,
                        "capture_screenshot": "on_failure",
                        "capture_ui_tree": True,
                        "scenarios": [
                            {
                                "name": "rpc_hang",
                                "actions": [{"action": "tap", "selector": "#hang"}],
                            }
                        ],
                    }
                },
            )
            elapsed = time.monotonic() - t0
            assert elapsed < 4.0
            assert run_to.status == RunStatus.ERROR
            assert any(
                ev.error is not None and ev.error.error_type == "TimeoutError" for ev in ev_to
            )
        finally:
            _stop_ws_server(hang_ctrl)

        # 4. Mid-action connection drop / reset handled cleanly without hanging
        drop_url, _, drop_ctrl = _run_controlled_ws_rpc_server("drop_mid_action")
        try:
            t0 = time.monotonic()
            run_drop, ev_drop = runner.run(
                engines=["mobile"],
                timeout_seconds=15.0,
                engine_options_override={
                    "mobile": {
                        "mode": "native",
                        "ws_url": drop_url,
                        "auto_start_daemon": False,
                        "rpc_timeout_seconds": 1.0,
                        "scenarios": [
                            {
                                "name": "rpc_drop",
                                "actions": [{"action": "tap", "selector": "#drop"}],
                            }
                        ],
                    }
                },
            )
            assert (time.monotonic() - t0) < 4.0
            assert run_drop.status == RunStatus.FAILED
            assert ev_drop[0].error is not None
            assert ev_drop[0].error.error_type == "MobileCLITransportError"
        finally:
            _stop_ws_server(drop_ctrl)

        # 5. Subprocess daemon crashes mid-execution -> exit code + daemon log evidence reported
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            crash_port = int(s.getsockname()[1])

        crash_daemon = tmp_path / "crash_mobilecli_daemon.py"
        crash_lines = [
            "import asyncio, json, os, sys",
            "from qamesh.engines.mobilewright.ws_rpc import (",
            "    build_ws_frame, expected_ws_accept, read_ws_frame,",
            ")",
            "port = int(sys.argv[1])",
            "async def handler(reader, writer):",
            "    raw = await reader.readuntil(b'\\r\\n\\r\\n')",
            "    hdrs = {}",
            "    for ln in raw.decode('latin-1').split('\\r\\n')[1:]:",
            "        if ':' in ln:",
            "            k, _, v = ln.partition(':')",
            "            hdrs[k.strip().lower()] = v.strip()",
            "    acc = expected_ws_accept(hdrs['sec-websocket-key'])",
            "    resp = (",
            "        'HTTP/1.1 101 Switching Protocols\\r\\n'",
            "        'Upgrade: websocket\\r\\nConnection: Upgrade\\r\\n'",
            "        f'Sec-WebSocket-Accept: {acc}\\r\\n\\r\\n'",
            "    )",
            "    writer.write(resp.encode('latin-1'))",
            "    await writer.drain()",
            "    while True:",
            "        _, op, payload = await read_ws_frame(reader)",
            "        if op != 1: break",
            "        req = json.loads(payload.decode('utf-8'))",
            "        if req['method'] == 'session.start':",
            "            res = {",
            "                'jsonrpc': '2.0',",
            "                'id': req['id'],",
            "                'result': {'session_id': 's-crash'},",
            "            }",
            "            frame = build_ws_frame(1, json.dumps(res).encode('utf-8'), masked=False)",
            "            writer.write(frame)",
            "            await writer.drain()",
            "        else:",
            "            sys.stderr.write('fatal: daemon crash token=daemonSecret123\\n')",
            "            sys.stderr.flush()",
            "            os._exit(42)",
            "async def main():",
            "    srv = await asyncio.start_server(handler, '127.0.0.1', port)",
            "    async with srv: await srv.serve_forever()",
            "asyncio.run(main())",
        ]
        crash_daemon.write_text("\n".join(crash_lines), encoding="utf-8")
        run_crash, ev_crash = runner.run(
            engines=["mobile"],
            timeout_seconds=15.0,
            engine_options_override={
                "mobile": {
                    "mode": "native",
                    "ws_url": f"ws://127.0.0.1:{crash_port}/rpc",
                    "auto_start_daemon": True,
                    "mobilecli_binary": sys.executable,
                    "daemon_args": [str(crash_daemon), str(crash_port)],
                    "rpc_timeout_seconds": 3.0,
                    "scenarios": [
                        {
                            "name": "daemon_mid_crash",
                            "actions": [{"action": "tap", "selector": "#crash"}],
                        }
                    ],
                }
            },
        )
        assert run_crash.status == RunStatus.ERROR
        assert ev_crash[0].error is not None
        assert ev_crash[0].error.error_type == "MobileCLIDaemonTerminatedError"
        assert "exit code 42" in ev_crash[0].error.message
        log_refs = [
            ref
            for ref in ev_crash[0].evidence
            if ref.kind == EvidenceKind.LOG and "mobilecli-daemon" in ref.path
        ]
        assert len(log_refs) == 1
        daemon_log_txt = Path(log_refs[0].path).read_text(encoding="utf-8")
        assert "daemonSecret123" not in daemon_log_txt
        assert "***REDACTED***" in daemon_log_txt
    finally:
        store.close()
        _stop_ws_server(ok_ctrl)


# ---------------------------------------------------------------------------
# REM-021 — Dashboard bundle optimization verification
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_rem021_dashboard_code_splitting_chunks_and_serving(tmp_path: Path) -> None:
    import httpx

    from qamesh.dashboard import (
        create_dashboard_server,
        export_static_bundle,
        resolve_dashboard_assets_dir,
    )

    assets_root = resolve_dashboard_assets_dir()
    assert assets_root is not None
    js_files = list((assets_root / "assets").glob("*.js"))
    assert js_files

    names = {p.name for p in js_files}
    expected_prefixes = (
        "index-",
        "vendor-react-",
        "vendor-charts-",
        "vendor-zrender-",
        "TrendsView-",
        "RunTimelineView-",
        "RunCompareView-",
        "DomainInsightsView-",
        "InspectorPanel-",
        "LightboxModal-",
    )
    for prefix in expected_prefixes:
        assert any(name.startswith(prefix) for name in names), (
            f"Expected split JS chunk starting with '{prefix}' in {sorted(names)}"
        )

    entry_chunks = [p for p in js_files if p.name.startswith("index-")]
    assert entry_chunks
    assert entry_chunks[0].stat().st_size < 100_000
    assert all(p.stat().st_size < 500_000 for p in js_files), (
        f"Expected all chunks < 500 KB: {[(p.name, p.stat().st_size) for p in js_files]}"
    )

    cfg = _cfg(tmp_path)
    store = SQLiteStore(cfg.storage.sqlite_path)
    reg = _registry_with(engines=[TopLevelStateAdapterA()])
    runner = ExecutionRunner(config=cfg, registry=reg, store=store)
    try:
        run, _ = runner.run(engines=["iso_state_a"], timeout_seconds=10.0)
        bundle_dir = tmp_path / "dash_bundle"
        summary = export_static_bundle(
            cfg,
            store,
            reg,
            output_dir=bundle_dir,
            run_id=run.run_id,
        )
        assert summary["assets_bundled"] is True
        for js_file in js_files:
            assert (bundle_dir / "assets" / js_file.name).is_file()

        server = create_dashboard_server(
            cfg,
            host="127.0.0.1",
            port=0,
            registry=reg,
        )
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        try:
            index_resp = httpx.get(f"{server.url}/", timeout=5.0)
            assert index_resp.status_code == 200
            match = re.search(r"assets/(index-[^\"']+\.js)", index_resp.text)
            assert match is not None
            for js_file in js_files[:4]:
                chunk_resp = httpx.get(f"{server.url}/assets/{js_file.name}", timeout=5.0)
                assert chunk_resp.status_code == 200
        finally:
            server.shutdown()
            server.close()
            srv_thread.join(timeout=3.0)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# REM-022 — Fail-closed Windows worker ACL enforcement
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_rem022_windows_acl_fail_closed_and_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import qamesh.core.execution.isolated_worker as isolated_worker

    cfg = _cfg(tmp_path, worker_isolation="process")
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(
        config=cfg,
        registry=_registry_with(engines=[TopLevelStateAdapterA()]),
        store=store,
    )

    real_run = subprocess.run
    real_popen = subprocess.Popen
    popen_calls: list[list[str]] = []

    def _temp_names(pattern: str) -> set[str]:
        return {p.name for p in Path(tempfile.gettempdir()).glob(pattern)}

    def _spy_popen(cmd: list[str], **kwargs: Any) -> Any:
        popen_calls.append(list(cmd))
        return real_popen(cmd, **kwargs)

    existing_dir = tmp_path / "payload_acl_dir"
    existing_dir.mkdir()

    try:
        monkeypatch.setattr(isolated_worker, "_is_windows", lambda: True)
        monkeypatch.setattr(isolated_worker.subprocess, "Popen", _spy_popen)

        # 1. SID resolution failure aborts dir creation, payload write, and worker startup
        monkeypatch.setattr(isolated_worker, "_get_current_windows_sid", lambda: None)
        before_sid_dirs = _temp_names("qamesh_rem022_sid_*")
        with pytest.raises(PermissionError, match="SID"):
            create_secure_worker_dir(prefix="qamesh_rem022_sid_")
        assert _temp_names("qamesh_rem022_sid_*") == before_sid_dirs

        with pytest.raises(PermissionError, match="SID"):
            write_secure_worker_payload(existing_dir, "request.json", {"secret": "tok_sid_999"})
        assert not (existing_dir / "request.json").exists()

        before_worker_dirs = _temp_names("qamesh_w_*")
        with pytest.raises(PermissionError, match="SID"):
            runner.run(engines=["iso_state_a"])
        assert popen_calls == []
        assert _temp_names("qamesh_w_*") == before_worker_dirs

        # 2. Non-zero icacls return code aborts dir ACL, file ACL, and worker startup
        monkeypatch.setattr(
            isolated_worker,
            "_get_current_windows_sid",
            lambda: "S-1-5-21-1000-1001-1002-1001",
        )

        def _failing_icacls_run(cmd: Any, **kwargs: Any) -> Any:
            if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "icacls":
                return subprocess.CompletedProcess(
                    args=list(cmd),
                    returncode=1,
                    stdout="",
                    stderr="Access is denied. Authorization: Bearer acl_stderr_secret_123",
                )
            return real_run(cmd, **kwargs)

        monkeypatch.setattr(isolated_worker.subprocess, "run", _failing_icacls_run)

        before_nz_dirs = _temp_names("qamesh_rem022_nz_*")
        with pytest.raises(PermissionError) as exc_dir:
            create_secure_worker_dir(prefix="qamesh_rem022_nz_")
        assert "acl_stderr_secret_123" not in str(exc_dir.value)
        assert _temp_names("qamesh_rem022_nz_*") == before_nz_dirs

        with pytest.raises(PermissionError) as exc_file:
            write_secure_worker_payload(existing_dir, "request.json", {"secret": "tok_nz_999"})
        assert "acl_stderr_secret_123" not in str(exc_file.value)
        assert not (existing_dir / "request.json").exists()

        with pytest.raises(PermissionError):
            runner.run(engines=["iso_state_a"])
        assert popen_calls == []
        assert _temp_names("qamesh_w_*") == before_worker_dirs

        # Even if directory ACL succeeds, failing file ACL removes dir + file and aborts
        def _fail_file_only_icacls(cmd: Any, **kwargs: Any) -> Any:
            if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "icacls":
                if len(cmd) > 1 and str(cmd[1]).endswith("request.json"):
                    return subprocess.CompletedProcess(
                        args=list(cmd),
                        returncode=5,
                        stdout="",
                        stderr="file acl denied",
                    )
                return subprocess.CompletedProcess(
                    args=list(cmd), returncode=0, stdout="ok", stderr=""
                )
            return real_run(cmd, **kwargs)

        monkeypatch.setattr(isolated_worker.subprocess, "run", _fail_file_only_icacls)
        with pytest.raises(PermissionError, match="exit code 5"):
            runner.run(engines=["iso_state_a"])
        assert popen_calls == []
        assert _temp_names("qamesh_w_*") == before_worker_dirs

        # 3. Missing icacls (FileNotFoundError) aborts and cleans up temp dir + request file
        def _missing_icacls_run(cmd: Any, **kwargs: Any) -> Any:
            if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "icacls":
                raise FileNotFoundError("icacls executable not found")
            return real_run(cmd, **kwargs)

        monkeypatch.setattr(isolated_worker.subprocess, "run", _missing_icacls_run)
        before_nf_dirs = _temp_names("qamesh_rem022_nf_*")
        with pytest.raises(PermissionError) as exc_nf_dir:
            create_secure_worker_dir(prefix="qamesh_rem022_nf_")
        assert isinstance(exc_nf_dir.value.__cause__, FileNotFoundError)
        assert _temp_names("qamesh_rem022_nf_*") == before_nf_dirs

        with pytest.raises(PermissionError) as exc_nf_file:
            write_secure_worker_payload(existing_dir, "request.json", {"secret": "tok_nf_999"})
        assert isinstance(exc_nf_file.value.__cause__, FileNotFoundError)
        assert not (existing_dir / "request.json").exists()

        with pytest.raises(PermissionError) as exc_nf_run:
            runner.run(engines=["iso_state_a"])
        assert isinstance(exc_nf_run.value.__cause__, FileNotFoundError)
        assert popen_calls == []
        assert _temp_names("qamesh_w_*") == before_worker_dirs
    finally:
        store.close()


# ---------------------------------------------------------------------------
# REM-023 — Synchronize shared-state deletions in process isolation
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("isolation_mode", ["thread", "process"])
def test_rem023_shared_state_deletion_sync_parity(
    tmp_path: Path,
    isolation_mode: str,
) -> None:
    cfg = _cfg(tmp_path, worker_isolation=isolation_mode)
    reg = _registry_with(
        engines=[
            TopLevelStateAdapterA(),
            TopLevelStateDeleterB(),
            TopLevelStateVerifierC(),
        ]
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=reg, store=store)

    try:
        run, events = runner.run(
            engines=["iso_state_a", "iso_state_deleter_b", "iso_state_verifier_c"],
            timeout_seconds=20.0,
            engine_options_override={"iso_state_a": {"tag": "delete-me"}},
        )
        assert run.status == RunStatus.PASSED
        by_case = {ev.test_case: ev for ev in events}

        assert by_case["state_deleter_b_case"].metadata["removed_a_exec"] == "delete-me"
        verifier_meta = by_case["state_verifier_c_case"].metadata
        assert verifier_meta["has_a_exec"] is False
        assert verifier_meta["has_a_teardown"] is False
        assert verifier_meta["a_setup"] == "modified-by-b"
        assert verifier_meta["b_added"] == "present-from-b"
        assert "a_exec" not in verifier_meta["keys"]
        assert "a_teardown" not in verifier_meta["keys"]
    finally:
        store.close()


@pytest.mark.integration
def test_rem023_retained_nonserializable_child_handle_and_stale_key_drop(
    tmp_path: Path,
) -> None:
    cfg = _cfg(tmp_path, worker_isolation="process")
    reg = _registry_with(
        engines=[
            TopLevelStateAdapterA(),
            TopLevelRetainedNonJSONChildAdapter(),
            TopLevelStateVerifierC(),
        ]
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    runner = ExecutionRunner(config=cfg, registry=reg, store=store)

    try:
        run, events = runner.run(
            engines=["iso_state_a", "iso_retained_child_lock", "iso_state_verifier_c"],
            timeout_seconds=20.0,
            engine_options_override={"iso_state_a": {"tag": "drop-via-pop"}},
        )
        assert run.status == RunStatus.PASSED
        by_case = {ev.test_case: ev for ev in events}
        verifier_meta = by_case["state_verifier_c_case"].metadata

        # Popped keys and keys overwritten with unserializable handles do not remain stale
        assert verifier_meta["has_a_exec"] is False
        assert verifier_meta["has_a_setup"] is False
        assert verifier_meta["has_child_only_lock"] is False
        assert verifier_meta["child_json_ok"] == "preserved"
        assert verifier_meta["non_serializable_keys"] == ["a_setup", "child_only_lock"]
    finally:
        store.close()
