"""Deterministic service layer backing the QAMesh MCP Server (zero LLM dependencies)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from qamesh.core.config import (
    ConfigError,
    PermissionProfile,
    QAMeshConfig,
    find_config_file,
    load_config,
    redact_secrets,
    redact_text,
)
from qamesh.core.discovery import (
    create_test_plan,
    discover_routes,
    identify_test_gaps,
    inspect_project,
)
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    LayerType,
    RunRecord,
    RunStatus,
    redact_event,
    redact_path,
)
from qamesh.core.execution import (
    ExecutionPolicy,
    ExecutionRunner,
    SessionLockManager,
    validate_generated_test_destination,
    verify_trusted_approval,
)
from qamesh.core.plugins import PluginRegistry, build_default_registry
from qamesh.core.reporting import (
    analyze_flakiness,
    build_run_report,
    compute_quality_trends,
    correlate_trace_evidence,
    format_run_report_markdown,
    format_run_report_text,
    inspect_failure_event,
    select_risk_based_tests,
)
from qamesh.core.storage import SQLiteStore


def _exit_code_for_run(run: RunRecord) -> int:
    if run.status == RunStatus.PASSED:
        return 0
    if run.status == RunStatus.FAILED:
        return 1
    return 2


def _summarize_executed_events(events: list[EventSchemaV1]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for raw_ev in events:
        ev = redact_event(raw_ev, sanitize_paths=True)
        summaries.append(
            {
                "event_id": ev.event_id,
                "span_id": ev.span_id,
                "parent_span_id": ev.parent_span_id,
                "engine_name": ev.engine_name,
                "layer": ev.layer.value,
                "suite_name": ev.suite_name,
                "test_case": ev.test_case,
                "status": ev.status.value,
                "duration_ms": ev.duration_ms,
                "error_fingerprint": ev.error_fingerprint,
                "error_message": ev.error.message if ev.error else None,
                "evidence_paths": [ref.path for ref in ev.evidence],
            }
        )
    return summaries


class QAMeshMCPService:
    """Thread-safe, deterministic control plane exposed via MCP tools, resources, and prompts."""

    def __init__(
        self,
        *,
        config_path: Path | None = None,
        root_dir: Path | None = None,
        permission_profile: PermissionProfile | None = None,
        session_locks: SessionLockManager | None = None,
    ) -> None:
        self._config_path = config_path.resolve() if config_path is not None else None
        if root_dir is not None:
            self._root_dir = root_dir.resolve()
        elif self._config_path is not None:
            self._root_dir = self._config_path.parent
        else:
            self._root_dir = Path.cwd().resolve()

        self._profile_override = permission_profile
        self._explicit_locks = session_locks is not None
        self._session_locks = session_locks or SessionLockManager()

    def _locks_for_cfg(self, resolved_cfg: QAMeshConfig) -> SessionLockManager:
        if self._explicit_locks:
            return self._session_locks
        lock_dir = resolved_cfg.execution.artifacts_dir.parent / ".locks"
        return SessionLockManager(lock_dir=lock_dir)

    def _validate_mcp_options(
        self,
        options_override: Mapping[str, Any] | None,
        *,
        policy: ExecutionPolicy,
        artifacts_root: Path,
        operation: str,
    ) -> None:
        if options_override is None:
            return
        policy.validate_options_override(options_override, operation=operation)
        path_keys_workspace_only = {"ts_project_dir", "pytest_paths", "storage_state_path"}
        path_keys_workspace_or_artifacts = {
            "script_path",
            "deepeval_report_path",
            "ragas_report_path",
            "promptfoo_report_path",
            "replay_trace_path",
            "baseline_screenshot_path",
        }
        url_http_keys = {"base_url", "url", "target_url", "start_urls"}
        url_ws_keys = {"ws_url", "mobile_ws_url"}

        def _walk(node: Any) -> None:
            if isinstance(node, Mapping):
                mapping = cast(Mapping[object, object], node)
                for raw_k, raw_v in mapping.items():
                    key = str(raw_k).lower().replace("-", "_")
                    if raw_v is None:
                        continue
                    if key in path_keys_workspace_only:
                        items = raw_v if isinstance(raw_v, (list, tuple)) else [raw_v]
                        for item in items:
                            if item is not None:
                                self._resolve_confined_path(
                                    str(item),
                                    allowed_roots=(self._root_dir,),
                                    label=key,
                                )
                    elif key in path_keys_workspace_or_artifacts:
                        self._resolve_confined_path(
                            str(raw_v),
                            allowed_roots=(self._root_dir, artifacts_root),
                            label=key,
                        )
                    elif key in url_http_keys:
                        items = raw_v if isinstance(raw_v, (list, tuple)) else [raw_v]
                        for item in items:
                            if isinstance(item, str):
                                policy.validate_url_scheme(item, allow_ws=False, label=key)
                    elif key in url_ws_keys and isinstance(raw_v, str):
                        policy.validate_url_scheme(raw_v, allow_ws=True, label=key)
                    else:
                        _walk(raw_v)
            elif isinstance(node, (list, tuple)):
                for item in cast(list[object] | tuple[object, ...], node):
                    _walk(item)

        _walk(options_override)

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    def load_config_and_policy(self) -> tuple[QAMeshConfig, ExecutionPolicy, Path | None]:
        resolved_cfg_file = (
            self._config_path
            if self._config_path is not None
            else find_config_file(cwd=self._root_dir)
        )
        if self._config_path is not None and not self._config_path.is_file():
            raise ConfigError(f"Configuration file not found: {self._config_path}")

        cfg = load_config(config_path=resolved_cfg_file, cwd=self._root_dir)
        profile = self._profile_override or cfg.mcp.permission_profile
        policy = ExecutionPolicy(
            permission_profile=profile,
            default_timeout_seconds=cfg.execution.default_timeout_seconds,
            allow_command_overrides=cfg.mcp.allow_command_overrides,
        )
        return cfg, policy, resolved_cfg_file

    def _open_runtime(
        self,
    ) -> tuple[QAMeshConfig, ExecutionPolicy, Path | None, PluginRegistry, SQLiteStore]:
        cfg, policy, cfg_file = self.load_config_and_policy()
        registry = build_default_registry(load_entrypoints=True)
        store = SQLiteStore(self._resolve_path(cfg.storage.sqlite_path))
        store.initialize()
        return cfg, policy, cfg_file, registry, store

    def _resolve_path(self, raw: Path) -> Path:
        if raw.is_absolute():
            return raw.resolve()
        return (self._root_dir / raw).resolve()

    def _resolve_confined_path(
        self,
        raw_path: str | Path,
        *,
        allowed_roots: tuple[Path, ...],
        label: str,
    ) -> Path:
        raw_str = str(raw_path)
        if not raw_str or "\x00" in raw_str:
            raise ValueError(f"{label} contains an invalid empty or NUL path")
        # Reject Windows NTFS Alternate Data Streams (e.g. foo.txt:hidden)
        drive_split = os.path.splitdrive(raw_str)[1]
        if ":" in drive_split:
            raise ValueError(f"{label} contains disallowed stream separator ':' in '{raw_str}'")
        candidate = Path(raw_str)
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (self._root_dir / candidate).resolve()
        )
        resolved_bases = tuple(base.resolve() for base in allowed_roots)
        if not any(resolved == base or base in resolved.parents for base in resolved_bases):
            raise ValueError(
                f"{label} must remain inside the allowed workspace or artifacts directory: "
                f"{raw_path}"
            )
        return resolved

    def _with_resolved_storage(self, cfg: QAMeshConfig) -> QAMeshConfig:
        return cfg.model_copy(
            update={
                "storage": cfg.storage.model_copy(
                    update={"sqlite_path": self._resolve_path(cfg.storage.sqlite_path)}
                ),
                "execution": cfg.execution.model_copy(
                    update={"artifacts_dir": self._resolve_path(cfg.execution.artifacts_dir)}
                ),
            }
        )

    @property
    def active_profile(self) -> PermissionProfile:
        _, policy, _ = self.load_config_and_policy()
        return policy.permission_profile

    # ------------------------------------------------------------------
    # Discovery & Planning (read_only safe)
    # ------------------------------------------------------------------

    def inspect_project(self) -> dict[str, Any]:
        cfg, policy, cfg_file, registry, store = self._open_runtime()
        try:
            inspection = inspect_project(
                config=cfg,
                registry=registry,
                store=store,
                root_dir=self._root_dir,
                config_file=cfg_file,
            )
            payload = inspection.model_dump(mode="json")
            payload["permission_profile"] = policy.permission_profile.value
            return payload
        finally:
            store.close()

    def list_engines(self) -> dict[str, Any]:
        from qamesh.engines.accessibility.scanner import resolve_axe_script_path

        cfg, policy, _, registry, store = self._open_runtime()
        try:
            has_axe = resolve_axe_script_path(root_dir=self._root_dir) is not None
            deps = {
                "httpx": importlib.util.find_spec("httpx") is not None,
                "pytest": importlib.util.find_spec("pytest") is not None,
                "playwright": importlib.util.find_spec("playwright") is not None,
                "mcp": importlib.util.find_spec("mcp") is not None,
                "mobilecli": shutil.which("mobilecli") is not None,
                "pa11y": shutil.which("pa11y") is not None,
                "k6": shutil.which("k6") is not None,
                "promptfoo": shutil.which("promptfoo") is not None,
                "deepeval": importlib.util.find_spec("deepeval") is not None,
                "ragas": importlib.util.find_spec("ragas") is not None,
                "axe_core": has_axe,
                "npx": shutil.which("npx") is not None,
            }
            return {
                "permission_profile": policy.permission_profile.value,
                "accessibility_scanner": "axe-core" if has_axe else "qamesh-builtin-wcag",
                "engines": [
                    {
                        **meta.model_dump(mode="json"),
                        "configured": cfg.engines.get(meta.name) is not None,
                        "enabled": (
                            cfg.engines[meta.name].enabled if meta.name in cfg.engines else False
                        ),
                    }
                    for meta in registry.list_engines()
                ],
                "optional_dependencies": deps,
            }
        finally:
            store.close()

    def discover_routes(
        self,
        *,
        layer: str | None = None,
        contains: str | None = None,
    ) -> dict[str, Any]:
        cfg, _, _ = self.load_config_and_policy()
        resolved_layer = LayerType(layer) if layer is not None else None
        result = discover_routes(
            config=cfg,
            root_dir=self._root_dir,
            layer=resolved_layer,
            contains=contains,
        )
        return result.model_dump(mode="json")

    def create_test_plan(
        self,
        *,
        engines: list[str] | None = None,
        layers: list[str] | None = None,
        route_filter: str | None = None,
        test_filter: str | None = None,
        suite_name: str = "default",
    ) -> dict[str, Any]:
        cfg, _, _, registry, store = self._open_runtime()
        try:
            resolved_layers = [LayerType(item) for item in layers] if layers else None
            plan = create_test_plan(
                config=cfg,
                registry=registry,
                root_dir=self._root_dir,
                engines=engines,
                target_layers=resolved_layers,
                route_filter=route_filter,
                test_filter=test_filter,
                suite_name=suite_name,
            )
            return plan.model_dump(mode="json")
        finally:
            store.close()

    def identify_test_gaps(self, *, recent_run_limit: int = 20) -> dict[str, Any]:
        cfg, _, _, _, store = self._open_runtime()
        try:
            return identify_test_gaps(
                config=cfg,
                store=store,
                root_dir=self._root_dir,
                recent_run_limit=recent_run_limit,
            )
        finally:
            store.close()

    # ------------------------------------------------------------------
    # Execution Tools (guarded by ExecutionPolicy & SessionLockManager)
    # ------------------------------------------------------------------

    def run_suite(
        self,
        *,
        engines: list[str] | None = None,
        suite_name: str = "default",
        test_filters: list[str] | None = None,
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
        options_override: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("run_suite")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)
            self._validate_mcp_options(
                options_override,
                policy=policy,
                artifacts_root=resolved_cfg.execution.artifacts_dir,
                operation="run_suite",
            )
            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            overrides = (
                cast(dict[str, dict[str, object]], options_override)
                if options_override is not None
                else None
            )
            run_record, events = runner.run(
                engines=engines,
                suite_name=suite_name,
                test_filters=tuple(test_filters or ()),
                timeout_seconds=resolved_timeout,
                engine_options_override=overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def run_test(
        self,
        *,
        test_filter: str,
        engine: str | None = None,
        suite_name: str = "default",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
        options_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("run_test")
            if not test_filter.strip():
                raise ValueError("test_filter must be a non-empty string")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)

            scoped_overrides: dict[str, dict[str, object]] | None = None
            if options_override is not None:
                if engine is None:
                    raise ValueError("Specify 'engine' when supplying options_override to run_test")
                scoped_overrides = {engine: cast(dict[str, object], options_override)}
                self._validate_mcp_options(
                    scoped_overrides,
                    policy=policy,
                    artifacts_root=resolved_cfg.execution.artifacts_dir,
                    operation="run_test",
                )

            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=[engine] if engine else None,
                suite_name=suite_name,
                test_filters=(test_filter,),
                timeout_seconds=resolved_timeout,
                engine_options_override=scoped_overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def run_api_tests(
        self,
        *,
        pytest_paths: list[str] | None = None,
        requests: list[dict[str, Any]] | None = None,
        base_url: str | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "api",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("run_api_tests")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)

            api_options: dict[str, object] = {}
            if requests is not None:
                api_options["mode"] = "httpx"
                api_options["requests"] = requests
            elif pytest_paths is not None:
                confined_pytest_paths = [
                    str(
                        self._resolve_confined_path(
                            path_item,
                            allowed_roots=(self._root_dir,),
                            label="pytest_paths",
                        )
                    )
                    for path_item in pytest_paths
                ]
                api_options["mode"] = "pytest"
                api_options["pytest_paths"] = confined_pytest_paths
            if base_url is not None:
                api_options["base_url"] = base_url

            overrides = {"api": api_options} if api_options else None
            self._validate_mcp_options(
                overrides,
                policy=policy,
                artifacts_root=resolved_cfg.execution.artifacts_dir,
                operation="run_api_tests",
            )
            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=["api"],
                suite_name=suite_name,
                test_filters=tuple(test_filters or ()),
                timeout_seconds=resolved_timeout,
                engine_options_override=overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def run_mobile_suite(
        self,
        *,
        scenarios: list[dict[str, Any]] | None = None,
        device_profiles: list[dict[str, Any]] | None = None,
        target_profiles: list[str] | None = None,
        ws_url: str | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "mobile",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("run_mobile_suite")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)

            mobile_opts: dict[str, object] = {}
            if scenarios is not None:
                mobile_opts["mode"] = "native"
                mobile_opts["scenarios"] = scenarios
            if device_profiles is not None:
                mobile_opts["device_profiles"] = device_profiles
            if target_profiles is not None:
                mobile_opts["target_profiles"] = target_profiles
            if ws_url is not None:
                mobile_opts["ws_url"] = ws_url

            overrides = {"mobile": mobile_opts} if mobile_opts else None
            self._validate_mcp_options(
                overrides,
                policy=policy,
                artifacts_root=resolved_cfg.execution.artifacts_dir,
                operation="run_mobile_suite",
            )
            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=["mobile"],
                suite_name=suite_name,
                test_filters=tuple(test_filters or ()),
                timeout_seconds=resolved_timeout,
                engine_options_override=overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def scan_accessibility(
        self,
        *,
        targets: list[dict[str, Any]] | None = None,
        device_profiles: list[dict[str, Any]] | None = None,
        target_profiles: list[str] | None = None,
        base_url: str | None = None,
        mode: str | None = None,
        fail_on_impacts: list[str] | None = None,
        fail_on_geometry_issues: bool | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "accessibility",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("scan_accessibility")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)

            a11y_opts: dict[str, object] = {}
            if mode is not None:
                a11y_opts["mode"] = mode
            if targets is not None:
                a11y_opts["targets"] = targets
            if device_profiles is not None:
                a11y_opts["device_profiles"] = device_profiles
            if target_profiles is not None:
                a11y_opts["target_profiles"] = target_profiles
            if base_url is not None:
                a11y_opts["base_url"] = base_url
            thresholds: dict[str, object] = {}
            if fail_on_impacts is not None:
                thresholds["fail_on_impacts"] = fail_on_impacts
            if fail_on_geometry_issues is not None:
                thresholds["fail_on_geometry_issues"] = fail_on_geometry_issues
            if thresholds:
                a11y_opts["thresholds"] = thresholds

            overrides = {"accessibility": a11y_opts} if a11y_opts else None
            self._validate_mcp_options(
                overrides,
                policy=policy,
                artifacts_root=resolved_cfg.execution.artifacts_dir,
                operation="scan_accessibility",
            )
            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=["accessibility"],
                suite_name=suite_name,
                test_filters=tuple(test_filters or ()),
                timeout_seconds=resolved_timeout,
                engine_options_override=overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def run_k6_profile(
        self,
        *,
        profiles: list[dict[str, Any]] | None = None,
        base_url: str | None = None,
        global_thresholds: list[dict[str, Any]] | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "perf",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("run_k6_profile")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)

            k6_opts: dict[str, object] = {}
            if profiles is not None:
                artifacts_root = resolved_cfg.execution.artifacts_dir
                safe_profiles: list[dict[str, Any]] = []
                for prof in profiles:
                    if isinstance(prof, dict) and prof.get("script_path") is not None:
                        updated = dict(prof)
                        updated["script_path"] = str(
                            self._resolve_confined_path(
                                str(prof["script_path"]),
                                allowed_roots=(self._root_dir, artifacts_root),
                                label="script_path",
                            )
                        )
                        safe_profiles.append(updated)
                    else:
                        safe_profiles.append(prof)
                k6_opts["profiles"] = safe_profiles
            if base_url is not None:
                k6_opts["base_url"] = base_url
            if global_thresholds is not None:
                k6_opts["global_thresholds"] = global_thresholds
            overrides = {"k6": k6_opts} if k6_opts else None
            self._validate_mcp_options(
                overrides,
                policy=policy,
                artifacts_root=resolved_cfg.execution.artifacts_dir,
                operation="run_k6_profile",
            )

            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=["k6"],
                suite_name=suite_name,
                test_filters=tuple(test_filters or ()),
                timeout_seconds=resolved_timeout,
                engine_options_override=overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def run_llm_evals(
        self,
        *,
        cases: list[dict[str, Any]] | None = None,
        mode: str | None = None,
        pass_threshold: float | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "evals",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("run_llm_evals")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)

            eval_opts: dict[str, object] = {}
            if cases is not None:
                eval_opts["cases"] = cases
            if mode is not None:
                eval_opts["mode"] = mode
            if pass_threshold is not None:
                eval_opts["pass_threshold"] = pass_threshold
            overrides = {"evals": eval_opts} if eval_opts else None
            self._validate_mcp_options(
                overrides,
                policy=policy,
                artifacts_root=resolved_cfg.execution.artifacts_dir,
                operation="run_llm_evals",
            )

            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=["evals"],
                suite_name=suite_name,
                test_filters=tuple(test_filters or ()),
                timeout_seconds=resolved_timeout,
                engine_options_override=overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def explore_device(
        self,
        *,
        start_urls: list[str] | None = None,
        personas: list[dict[str, Any]] | None = None,
        mobile_ws_url: str | None = None,
        mode: str | None = None,
        compile_draft: bool = False,
        fail_on_visual_issues: bool | None = None,
        suite_name: str = "explore",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("explore_device")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)

            exp_opts: dict[str, object] = {}
            if mode is not None:
                exp_opts["mode"] = mode
            if start_urls is not None:
                exp_opts["start_urls"] = start_urls
            if personas is not None:
                exp_opts["personas"] = personas
            if mobile_ws_url is not None:
                exp_opts["mobile_ws_url"] = mobile_ws_url
            if compile_draft:
                exp_opts["compile_draft"] = True
            if fail_on_visual_issues is not None:
                exp_opts["fail_on_visual_issues"] = fail_on_visual_issues
            overrides = {"explore": exp_opts} if exp_opts else None
            self._validate_mcp_options(
                overrides,
                policy=policy,
                artifacts_root=resolved_cfg.execution.artifacts_dir,
                operation="explore_device",
            )

            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=["explore"],
                suite_name=suite_name,
                timeout_seconds=resolved_timeout,
                engine_options_override=overrides,
                trace_id=trace_id,
            )
            return self._format_execution_fact_response(run_record, events)
        finally:
            store.close()

    def analyse_visual_accessibility(
        self,
        *,
        url: str,
        viewport_width: int = 1280,
        viewport_height: int = 720,
        rtl: bool = False,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        return self.scan_accessibility(
            targets=[{"name": "visual_audit", "url": url}],
            device_profiles=[
                {
                    "name": f"viewport_{viewport_width}x{viewport_height}",
                    "viewport_width": viewport_width,
                    "viewport_height": viewport_height,
                    "rtl": rtl,
                    "is_mobile": viewport_width < 600,
                    "has_touch": viewport_width < 600,
                }
            ],
            suite_name="visual-accessibility",
            trace_id=trace_id,
        )

    def replay_exploration(
        self,
        *,
        trace_path: str,
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
        continue_on_error: bool = False,
    ) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            policy.require_execute("replay_exploration")
            resolved_timeout = policy.resolve_timeout(timeout_seconds)
            resolved_cfg = self._with_resolved_storage(cfg)
            artifacts_root = resolved_cfg.execution.artifacts_dir

            resolved_trace = self._resolve_confined_path(
                trace_path,
                allowed_roots=(self._root_dir, artifacts_root),
                label="trace_path",
            )
            runner = ExecutionRunner(
                config=resolved_cfg,
                registry=registry,
                store=store,
                session_locks=self._locks_for_cfg(resolved_cfg),
            )
            run_record, events = runner.run(
                engines=["explore"],
                suite_name="replay",
                timeout_seconds=resolved_timeout,
                engine_options_override={
                    "explore": {
                        "mode": "replay",
                        "replay_trace_path": str(resolved_trace),
                        "continue_on_error": continue_on_error,
                    }
                },
                trace_id=trace_id,
            )
            summary = self._format_execution_fact_response(run_record, events)
            proposals: list[dict[str, Any]] = []
            failed_steps: list[dict[str, Any]] = []
            for ev in events:
                raw_props = ev.metadata.get("healing_proposals")
                if isinstance(raw_props, list):
                    proposals.extend(raw_props)
                raw_failed = ev.metadata.get("failed_steps")
                if isinstance(raw_failed, list):
                    failed_steps.extend(raw_failed)
            summary["healing_proposals"] = proposals
            summary["failed_steps"] = failed_steps
            summary["original_failure_preserved"] = True
            return summary
        finally:
            store.close()

    def generate_test_draft(
        self,
        *,
        trace_path: str,
        draft_format: str = "pytest",
        test_name: str | None = None,
        output_path: str | None = None,
        approved: bool = False,
        approval_token: str | None = None,
        approver: str | None = None,
        allow_overwrite: bool = False,
    ) -> dict[str, Any]:
        from qamesh.engines.explore import (
            ExplorationTrace,
            compile_trace_to_pytest,
            compile_trace_to_yaml,
        )

        cfg, policy, _ = self.load_config_and_policy()
        artifacts_root = self._resolve_path(cfg.execution.artifacts_dir)
        resolved_trace = self._resolve_confined_path(
            trace_path,
            allowed_roots=(self._root_dir, artifacts_root),
            label="trace_path",
        )
        if not resolved_trace.is_file():
            raise ValueError(f"Exploration trace not found: {resolved_trace}")

        fmt = draft_format.lower()
        if fmt not in {"pytest", "yaml"}:
            raise ValueError("draft_format must be 'pytest' or 'yaml'")
        typed_fmt: Literal["pytest", "yaml"] = "pytest" if fmt == "pytest" else "yaml"

        trace = ExplorationTrace.model_validate(
            json.loads(resolved_trace.read_text(encoding="utf-8"))
        )
        rendered = (
            compile_trace_to_pytest(trace, test_name=test_name)
            if typed_fmt == "pytest"
            else compile_trace_to_yaml(trace, scenario_name=test_name)
        )

        written_to: str | None = None
        approved_by: str | None = None
        approved_at: str | None = None
        approved_channel: str | None = None
        approved_identity_verified: bool | None = None
        approved_identity_source: str | None = None
        approved_identity_assurance: str | None = None
        claimed_approver: str | None = None
        if output_path is not None:
            policy.require_author("generate_test_draft(output_path=...)")
            _ = approved  # Caller-supplied boolean is never accepted as sole approval.
            verification = verify_trusted_approval(
                action="generate_test_draft(output_path=...)",
                channel="mcp",
                approval_token=approval_token,
                configured_secret=cfg.mcp.approval_token,
                interactive_confirmed=False,
                explicit_approver=approver,
            )
            resolved_out = validate_generated_test_destination(
                output_path,
                root_dir=self._root_dir,
                draft_format=typed_fmt,
                allow_overwrite=allow_overwrite,
            )
            self._atomic_write(resolved_out, rendered)
            written_to = str(resolved_out)
            approved_by = verification.approver
            approved_at = datetime.now(UTC).isoformat()
            approved_channel = verification.channel
            approved_identity_verified = verification.identity_verified
            approved_identity_source = verification.identity_source
            approved_identity_assurance = verification.identity_assurance
            claimed_approver = verification.claimed_approver

        return {
            "exploration_id": trace.exploration_id,
            "draft_format": fmt,
            "written_to": written_to,
            "approved_by": approved_by,
            "approved_at": approved_at,
            "approved_channel": approved_channel,
            "approved_identity_verified": approved_identity_verified,
            "approved_identity_source": approved_identity_source,
            "approved_identity_assurance": approved_identity_assurance,
            "claimed_approver": claimed_approver,
            "requires_approval": True,
            "content": rendered,
        }

    def approve_healing_proposal(
        self,
        *,
        proposal_path: str,
        proposal_id: str | None = None,
        decision: str = "approved",
        target_file: str | None = None,
        apply_patch: bool = False,
        approved: bool = False,
        approval_token: str | None = None,
        approver: str | None = None,
    ) -> dict[str, Any]:
        from qamesh.engines.explore import apply_or_update_healing_proposal

        cfg, policy, _ = self.load_config_and_policy()
        policy.require_author("approve_healing_proposal")
        norm_decision = decision.strip().lower()
        if norm_decision not in {"approved", "rejected"}:
            raise ValueError("decision must be 'approved' or 'rejected'")

        artifacts_root = self._resolve_path(cfg.execution.artifacts_dir)
        resolved_proposal = self._resolve_confined_path(
            proposal_path,
            allowed_roots=(self._root_dir, artifacts_root),
            label="proposal_path",
        )
        resolved_target = (
            self._resolve_confined_path(
                target_file,
                allowed_roots=(self._root_dir,),
                label="target_file",
            )
            if target_file is not None
            else None
        )
        return apply_or_update_healing_proposal(
            proposal_file=resolved_proposal,
            root_dir=self._root_dir,
            decision=cast(Literal["approved", "rejected"], norm_decision),
            proposal_id=proposal_id,
            target_file=resolved_target,
            apply_patch=apply_patch,
            approved=approved,
            approval_token=approval_token,
            configured_approval_secret=cfg.mcp.approval_token,
            interactive_confirmed=False,
            channel="mcp",
            actor=approver,
        )

    @staticmethod
    def _format_execution_fact_response(
        run_record: RunRecord,
        events: list[EventSchemaV1],
    ) -> dict[str, Any]:
        evidence_paths = sorted({redact_path(ref.path) for ev in events for ref in ev.evidence})
        fingerprints = sorted({ev.error_fingerprint for ev in events if ev.error_fingerprint})
        return {
            "run_id": run_record.run_id,
            "trace_id": run_record.trace_id,
            "status": run_record.status.value,
            "exit_code": _exit_code_for_run(run_record),
            "engines": run_record.engines,
            "duration_ms": run_record.duration_ms,
            "counts": {
                "total": run_record.total_events,
                "passed": run_record.passed_events,
                "failed": run_record.failed_events,
                "skipped": run_record.skipped_events,
                "error": run_record.error_events,
            },
            "evidence_paths": evidence_paths,
            "error_fingerprints": fingerprints,
            "events": _summarize_executed_events(events),
        }

    # ------------------------------------------------------------------
    # Investigation & Reporting (read_only safe unless writing files)
    # ------------------------------------------------------------------

    def inspect_failure(
        self,
        *,
        run_id: str | None = None,
        event_id: str | None = None,
        fingerprint: str | None = None,
        max_excerpt_bytes: int | None = None,
    ) -> dict[str, Any]:
        cfg, _, _, _, store = self._open_runtime()
        try:
            limit = max_excerpt_bytes or min(16384, cfg.mcp.max_evidence_bytes)
            artifacts_root = self._resolve_path(cfg.execution.artifacts_dir)
            inspection = inspect_failure_event(
                store,
                run_id=run_id,
                event_id=event_id,
                fingerprint=fingerprint,
                max_excerpt_bytes=limit,
                root_dir=self._root_dir,
                allowed_dirs=(self._root_dir, artifacts_root),
            )
            return inspection.model_dump(mode="json")
        finally:
            store.close()

    def correlate_evidence(
        self,
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        cfg, _, _, _, store = self._open_runtime()
        try:
            artifacts_root = self._resolve_path(cfg.execution.artifacts_dir)
            correlated = correlate_trace_evidence(
                store,
                run_id=run_id,
                trace_id=trace_id,
                max_excerpt_bytes=min(8192, cfg.mcp.max_evidence_bytes),
                root_dir=self._root_dir,
                allowed_dirs=(self._root_dir, artifacts_root),
            )
            return correlated.model_dump(mode="json")
        finally:
            store.close()

    def cluster_failures(
        self,
        *,
        run_id: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        _, _, _, _, store = self._open_runtime()
        try:
            events: list[EventSchemaV1] = []
            if run_id is not None:
                run = store.get_run(run_id)
                if run is None:
                    raise ValueError(f"Run '{run_id}' not found")
                events = store.list_events(run_id)
                scope = f"run:{run_id}"
            else:
                runs = store.list_runs(limit=limit)
                for run in runs:
                    events.extend(store.list_events(run.run_id))
                scope = f"recent_runs:{len(runs)}"

            grouped: dict[str, list[EventSchemaV1]] = defaultdict(list)
            for ev in events:
                if ev.status in (EventStatus.FAILED, EventStatus.ERROR):
                    fp = ev.error_fingerprint or f"unclassified:{ev.engine_name}:{ev.test_case}"
                    grouped[fp].append(ev)

            clusters: list[dict[str, Any]] = []
            for fp, items in grouped.items():
                first_err = next((ev.error for ev in items if ev.error is not None), None)
                clusters.append(
                    {
                        "fingerprint": fp,
                        "error_type": first_err.error_type if first_err else "Failure",
                        "message": first_err.message if first_err else "Failure",
                        "count": len(items),
                        "run_ids": sorted({ev.run_id for ev in items}),
                        "engines": sorted({ev.engine_name for ev in items}),
                        "layers": sorted({ev.layer.value for ev in items}),
                        "test_cases": sorted({f"{ev.suite_name}::{ev.test_case}" for ev in items}),
                        "evidence_paths": sorted(
                            {redact_path(ref.path) for ev in items for ref in ev.evidence}
                        ),
                    }
                )
            clusters.sort(key=lambda item: (-int(item["count"]), str(item["fingerprint"])))
            return {
                "scope": scope,
                "total_failures": sum(int(c["count"]) for c in clusters),
                "cluster_count": len(clusters),
                "clusters": clusters,
            }
        finally:
            store.close()

    def get_run_summary(self, *, run_id: str | None = None) -> dict[str, Any]:
        _, _, _, _, store = self._open_runtime()
        try:
            target_run: RunRecord | None
            if run_id is not None:
                target_run = store.get_run(run_id)
                if target_run is None:
                    raise ValueError(f"Run '{run_id}' not found")
            else:
                recent = store.list_runs(limit=1)
                if not recent:
                    raise ValueError("No runs stored yet")
                target_run = recent[0]

            events = store.list_events(target_run.run_id)
            report = build_run_report(target_run, events)
            return report.model_dump(mode="json")
        finally:
            store.close()

    def get_quality_trends(self, *, limit: int = 20) -> dict[str, Any]:
        _, _, _, _, store = self._open_runtime()
        try:
            trends = compute_quality_trends(store, limit=limit)
            return trends.model_dump(mode="json")
        finally:
            store.close()

    def compare_devices(
        self,
        *,
        run_id: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        _, _, _, _, store = self._open_runtime()
        try:
            events: list[EventSchemaV1] = []
            if run_id is not None:
                run = store.get_run(run_id)
                if run is None:
                    raise ValueError(f"Run '{run_id}' not found")
                events = store.list_events(run_id)
                scope = f"run:{run_id}"
            else:
                runs = store.list_runs(limit=limit)
                for r in runs:
                    events.extend(store.list_events(r.run_id))
                scope = f"recent_runs:{len(runs)}"

            grouped: dict[str, list[EventSchemaV1]] = defaultdict(list)
            for ev in events:
                if not ev.device_info:
                    continue
                profile_key = str(
                    ev.device_info.get("profile_name")
                    or ev.device_info.get("model")
                    or ev.device_info.get("browser")
                    or ev.device_info.get("platform")
                    or "default"
                )
                grouped[profile_key].append(ev)

            devices: list[dict[str, Any]] = []
            for key in sorted(grouped):
                items = grouped[key]
                passed = sum(1 for ev in items if ev.status == EventStatus.PASSED)
                failed = sum(1 for ev in items if ev.status == EventStatus.FAILED)
                errors = sum(1 for ev in items if ev.status == EventStatus.ERROR)
                total = len(items)
                pass_rate = round((passed / total) * 100.0, 2) if total else 0.0
                avg_dur = (
                    round(sum(float(ev.duration_ms or 0.0) for ev in items) / total, 2)
                    if total
                    else 0.0
                )
                a11y_sum = sum(float(ev.metrics.get("a11y_violations", 0.0)) for ev in items)
                geom_sum = sum(float(ev.metrics.get("geometry_issues", 0.0)) for ev in items)
                devices.append(
                    {
                        "device_profile": key,
                        "sample_device_info": dict(items[-1].device_info),
                        "total_events": total,
                        "passed": passed,
                        "failed": failed,
                        "errors": errors,
                        "pass_rate_percent": pass_rate,
                        "avg_duration_ms": avg_dur,
                        "total_a11y_violations": int(a11y_sum),
                        "total_geometry_issues": int(geom_sum),
                        "engines": sorted({ev.engine_name for ev in items}),
                    }
                )

            return {
                "scope": scope,
                "device_count": len(devices),
                "devices": devices,
            }
        finally:
            store.close()

    def analyze_flakiness(
        self,
        *,
        limit: int = 30,
        engine: str | None = None,
    ) -> dict[str, Any]:
        _, _, _, _, store = self._open_runtime()
        try:
            report = analyze_flakiness(store, limit=limit, engine=engine)
            return report.model_dump(mode="json")
        finally:
            store.close()

    def select_risk_tests(
        self,
        *,
        changed_files: list[str] | None = None,
        history_limit: int = 30,
        max_tests: int | None = None,
        min_risk_score: float = 0.0,
    ) -> dict[str, Any]:
        cfg, _, _, registry, store = self._open_runtime()
        try:
            plan = select_risk_based_tests(
                config=cfg,
                registry=registry,
                store=store,
                root_dir=self._root_dir,
                changed_files=changed_files or [],
                history_limit=history_limit,
                max_tests=max_tests,
                min_risk_score=min_risk_score,
            )
            return plan.model_dump(mode="json")
        finally:
            store.close()

    def list_notifiers(self) -> dict[str, Any]:
        cfg, policy, _, registry, store = self._open_runtime()
        try:
            notifiers_out: list[dict[str, Any]] = []
            for meta in registry.list_notifiers():
                cfg_entry = cfg.notifiers.get(meta.name)
                entry = meta.model_dump(mode="json")
                entry["configured"] = cfg_entry is not None
                entry["enabled"] = cfg_entry.enabled if cfg_entry is not None else False
                notifiers_out.append(entry)
            return {
                "permission_profile": policy.permission_profile.value,
                "notifiers": notifiers_out,
            }
        finally:
            store.close()

    def open_report(
        self,
        *,
        run_id: str | None = None,
        report_format: str = "markdown",
        output_path: str | None = None,
    ) -> dict[str, Any]:
        cfg, policy, _, _, store = self._open_runtime()
        try:
            fmt = report_format.lower()
            if fmt not in {"markdown", "text", "json"}:
                raise ValueError("report_format must be one of: markdown, text, json")

            target_run: RunRecord | None
            if run_id is not None:
                target_run = store.get_run(run_id)
                if target_run is None:
                    raise ValueError(f"Run '{run_id}' not found")
            else:
                recent = store.list_runs(limit=1)
                if not recent:
                    raise ValueError("No runs stored yet")
                target_run = recent[0]

            events = store.list_events(target_run.run_id)
            report = build_run_report(target_run, events)
            if fmt == "json":
                content = json.dumps(report.model_dump(mode="json"), indent=2, default=str)
            elif fmt == "text":
                content = format_run_report_text(report)
            else:
                content = format_run_report_markdown(report)

            written_to: str | None = None
            if output_path is not None:
                policy.require_execute("open_report(output_path=...)")
                artifacts_root = self._resolve_path(cfg.execution.artifacts_dir)
                resolved_out = self._resolve_confined_path(
                    output_path,
                    allowed_roots=(self._root_dir, artifacts_root),
                    label="output_path",
                )
                in_artifacts = (
                    resolved_out == artifacts_root or artifacts_root in resolved_out.parents
                )
                allowed_suffixes = {".md", ".markdown", ".txt", ".json", ".html"}
                if not in_artifacts and resolved_out.suffix.lower() not in allowed_suffixes:
                    policy.require_author("open_report(non_report_file=...)")
                if not in_artifacts and resolved_out.exists():
                    policy.require_author("open_report(overwrite_workspace_file=...)")
                self._atomic_write(resolved_out, redact_text(content))
                written_to = str(resolved_out)

            return {
                "run_id": target_run.run_id,
                "trace_id": target_run.trace_id,
                "format": fmt,
                "written_to": written_to,
                "content": redact_text(content),
            }
        finally:
            store.close()

    # ------------------------------------------------------------------
    # Resource Helpers
    # ------------------------------------------------------------------

    def read_config_resource(self) -> str:
        cfg, _, _ = self.load_config_and_policy()
        redacted = redact_secrets(cfg.model_dump(mode="json"))
        return json.dumps(redacted, indent=2, default=str)

    def read_engines_resource(self) -> str:
        return json.dumps(self.list_engines(), indent=2, default=str)

    def read_latest_run_resource(self) -> str:
        _, _, _, _, store = self._open_runtime()
        try:
            runs = store.list_runs(limit=1)
            if not runs:
                return json.dumps({"runs": [], "message": "No runs recorded yet"}, indent=2)
            latest = runs[0]
            report = build_run_report(latest, store.list_events(latest.run_id))
            return json.dumps(report.model_dump(mode="json"), indent=2, default=str)
        finally:
            store.close()

    def read_run_resource(self, run_id: str) -> str:
        return json.dumps(self.get_run_summary(run_id=run_id), indent=2, default=str)

    def read_devices_resource(self) -> str:
        cfg, _, _, _, store = self._open_runtime()
        try:
            configured: dict[str, Any] = {}
            for eng_name in ("mobile", "accessibility"):
                eng_cfg = cfg.engines.get(eng_name)
                if eng_cfg is not None:
                    profiles = eng_cfg.options.get("device_profiles")
                    if isinstance(profiles, list):
                        configured[eng_name] = redact_secrets(profiles)

            observed: dict[str, dict[str, Any]] = {}
            for run in store.list_runs(limit=20):
                for ev in store.list_events(run.run_id):
                    if ev.device_info:
                        key = str(
                            ev.device_info.get("profile_name")
                            or ev.device_info.get("model")
                            or ev.device_info.get("browser")
                            or "default"
                        )
                        observed[key] = dict(ev.device_info)

            return json.dumps(
                {
                    "configured_profiles": configured,
                    "observed_devices": observed,
                },
                indent=2,
                default=str,
            )
        finally:
            store.close()

    def read_coverage_resource(self) -> str:
        return json.dumps(self.identify_test_gaps(recent_run_limit=20), indent=2, default=str)

    def read_trends_resource(self) -> str:
        return json.dumps(self.get_quality_trends(limit=20), indent=2, default=str)

    def read_flakiness_resource(self) -> str:
        return json.dumps(self.analyze_flakiness(limit=30), indent=2, default=str)
