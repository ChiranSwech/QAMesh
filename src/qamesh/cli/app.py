"""Command-line interface for QAMesh deterministic execution and run inspection."""

from __future__ import annotations

import glob
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import sys
import uuid
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import typer
import yaml

from qamesh import __version__
from qamesh.core.config import (
    ConfigError,
    PermissionProfile,
    ProviderInstanceConfig,
    QAMeshConfig,
    find_config_file,
    load_config,
    redact_secrets,
    redact_text,
)
from qamesh.core.events import (
    EventSchemaV1,
    EvidenceKind,
    EvidenceRef,
    RunRecord,
    RunStatus,
    format_traceparent,
    is_valid_span_id,
    is_valid_trace_id,
    redact_event,
    redact_run,
)
from qamesh.core.execution import (
    APPROVAL_TOKEN_ENV_VAR,
    ExecutionPolicy,
    ExecutionPolicyError,
    ExecutionRunner,
    ExecutionRunnerError,
    PermissionDeniedError,
)
from qamesh.core.importers import ImportContext, build_importer_registry
from qamesh.core.importers.base import ImportErrorBase
from qamesh.core.logging import configure_logging
from qamesh.core.plugins import PluginRegistry, PluginRegistryError, build_default_registry
from qamesh.core.reporting import (
    JiraRequirementClient,
    ReleaseGatePolicy,
    analyze_flakiness,
    build_run_report,
    build_standalone_html_from_store,
    build_trace_report,
    format_run_report_html,
    format_run_report_markdown,
    format_run_report_text,
    format_trace_report_text,
    load_requirement_inventory,
    load_run_events,
    load_test_impact_map,
    render_html_pdf,
    select_risk_based_tests,
)
from qamesh.core.reporting.interoperability import format_junit_xml, format_sarif
from qamesh.core.storage import SQLiteStore, StorageError
from qamesh.core.storage.merge import merge_databases
from qamesh.core.storage.prune import prune_runs
from qamesh.notifiers.common import NotifierDeliveryError
from qamesh.notifiers.connectivity import check_notifier_connectivity
from qamesh.notifiers.test_management import check_mappings, resolve_external_id
from qamesh.notifiers.testrail import TestRailCredentials, create_testrail_run

app = typer.Typer(
    name="qamesh",
    help="QAMesh: AI-first hybrid quality engineering platform.",
    no_args_is_help=True,
    add_completion=False,
)
engines_app = typer.Typer(help="Discover and inspect registered QAMesh engine adapters.")
notifiers_app = typer.Typer(help="Discover and inspect registered QAMesh notification plugins.")
testrail_app = typer.Typer(help="Create and manage explicit TestRail run setup actions.")
runs_app = typer.Typer(help="Inspect persisted test runs, reports, and cross-layer traces.")
plan_app = typer.Typer(help="Generate deterministic and risk-based execution plans.")
plugin_app = typer.Typer(help="Scaffold and inspect external QAMesh plugins.")
mcp_app = typer.Typer(
    help="Serve the QAMesh MCP control plane for IDE AI assistants.",
    no_args_is_help=True,
)
report_app = typer.Typer(
    help="Serve the interactive web dashboard or export a static report bundle.",
    no_args_is_help=True,
)
cloud_app = typer.Typer(
    help="Synchronize local QAMesh runs with an authorized hosted service.",
    no_args_is_help=True,
)
explore_app = typer.Typer(
    help="Review, approve, or apply exploration self-healing proposals.",
    no_args_is_help=True,
)
requirements_app = typer.Typer(
    help="Import and refresh offline requirements inventory snapshots.",
    no_args_is_help=True,
)
app.add_typer(engines_app, name="engines")
app.add_typer(notifiers_app, name="notifiers")
notifiers_app.add_typer(testrail_app, name="testrail")
app.add_typer(runs_app, name="runs")
app.add_typer(plan_app, name="plan")
app.add_typer(plugin_app, name="plugin")
app.add_typer(mcp_app, name="mcp")
app.add_typer(report_app, name="report")
app.add_typer(explore_app, name="explore")
app.add_typer(requirements_app, name="requirements")
app.add_typer(cloud_app, name="cloud")

_REPORT_FORMATS: frozenset[str] = frozenset(
    {"text", "markdown", "json", "html", "junit", "sarif", "pdf"}
)


@cloud_app.command("push")
def cloud_push_cmd(
    run_id: Annotated[str, typer.Argument(help="Completed local run ID to upload.")],
    endpoint: Annotated[
        str | None,
        typer.Option("--endpoint", help="Hosted QAMesh base URL (defaults to QAMESH_CLOUD_URL)."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
) -> None:
    """Upload one completed, redacted run as metadata only."""
    try:
        from qamesh_cloud.client import push_run
    except ImportError as exc:
        typer.echo("Install services/qamesh-cloud[client] to use cloud push.", err=True)
        raise typer.Exit(code=2) from exc
    target = endpoint or os.environ.get("QAMESH_CLOUD_URL", "").strip()
    token = os.environ.get("QAMESH_CLOUD_TOKEN", "").strip()
    if not target or not token:
        typer.echo("Set QAMESH_CLOUD_URL and QAMESH_CLOUD_TOKEN before cloud push.", err=True)
        raise typer.Exit(code=2)
    try:
        replayed = push_run(run_id, endpoint=target, token=token, config_path=config)
    except (RuntimeError, ValueError, ConfigError, StorageError) as exc:
        typer.echo(f"Cloud push failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(
        f"Run {run_id} was already received by QAMesh Cloud."
        if replayed
        else f"Run {run_id} uploaded to QAMesh Cloud."
    )


def _print_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_runtime(
    config_path: Path | None,
) -> tuple[QAMeshConfig, PluginRegistry, SQLiteStore]:
    cfg = load_config(config_path=config_path)
    configure_logging(level=cfg.logging.level, json_format=cfg.logging.json_format)
    registry = build_default_registry(load_entrypoints=True)
    store = SQLiteStore(cfg.storage.sqlite_path)
    return cfg, registry, store


_OPTIONAL_REMEDIATION: dict[str, str] = {
    "httpx": "pip install 'qamesh[api]'",
    "pytest": "pip install 'qamesh[api]'",
    "playwright": "pip install 'qamesh[web]' && playwright install chromium",
    "mcp": "pip install 'qamesh[mcp]'",
    "mobilecli": "Install mobilecli binary and ensure 'mobilecli' is on PATH",
    "pa11y": "npm install -g pa11y (optional alternative to Playwright accessibility mode)",
    "k6": "Install Grafana k6 binary and ensure 'k6' is on PATH",
    "promptfoo": "npm install -g promptfoo (optional Promptfoo subprocess bridge)",
    "deepeval": (
        "pip install deepeval (optional, or feed deepeval_report_path / deterministic cases)"
    ),
    "ragas": "pip install ragas (optional, or feed ragas_report_path / deterministic cases)",
    "axe_core": (
        "npm install axe-core (or set QAMESH_AXE_SCRIPT_PATH; otherwise uses qamesh-builtin-wcag)"
    ),
    "npx": "Install Node.js/npm to invoke TypeScript Playwright, Mobilewright, or Promptfoo CLIs",
}


def _optional_dependency_status(root_dir: Path | None = None) -> dict[str, bool]:
    from qamesh.engines.accessibility.scanner import resolve_axe_script_path

    has_axe = resolve_axe_script_path(root_dir=root_dir) is not None
    return {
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


def _build_remediation_hints(optional_deps: dict[str, bool]) -> dict[str, str]:
    return {
        name: _OPTIONAL_REMEDIATION[name]
        for name, available in optional_deps.items()
        if not available and name in _OPTIONAL_REMEDIATION
    }


def _command_is_available(command: object, *, base_dir: Path | None = None) -> tuple[bool, str]:
    """Check whether a configured executable is on PATH or names an existing file."""
    if isinstance(command, list):
        executable = str(command[0]).strip() if command else ""
    else:
        executable = str(command).strip() if command is not None else ""
    if not executable:
        return False, ""

    executable_path = Path(executable).expanduser()
    has_path_separator = "/" in executable or "\\" in executable
    if executable_path.is_absolute():
        available = executable_path.is_file()
    elif has_path_separator:
        candidate = base_dir / executable_path if base_dir is not None else executable_path
        available = candidate.is_file()
    else:
        available = shutil.which(executable) is not None
    return available, Path(executable).name


def _playwright_browser_available(options: dict[str, Any], root_dir: Path) -> bool:
    """Check a configured Playwright browser binary without launching a browser."""
    executable_path = options.get("executable_path")
    if executable_path:
        path = Path(str(executable_path)).expanduser()
        if not path.is_absolute():
            path = root_dir / path
        return path.is_file()
    try:
        from playwright.sync_api import sync_playwright

        browser_name = str(options.get("browser", "chromium"))
        with sync_playwright() as playwright:
            browser_type = getattr(playwright, browser_name)
            return Path(browser_type.executable_path).is_file()
    except Exception:
        return False


def _plugin_prerequisites(
    kind: str,
    name: str,
    options: dict[str, Any],
    optional_deps: dict[str, bool],
    root_dir: Path,
) -> list[dict[str, Any]]:
    """Check known local prerequisites without executing commands or making network calls."""
    dependencies: list[tuple[str, bool, str]] = []
    if kind == "notifier":
        if name == "github_checks":
            for option, env_option, default_env in (
                ("token", "token_env", "GITHUB_TOKEN"),
                ("repository", "repository_env", "GITHUB_REPOSITORY"),
                ("head_sha", "head_sha_env", "GITHUB_SHA"),
            ):
                env_name = str(options.get(env_option) or default_env)
                available = bool(options.get(option) or os.environ.get(env_name, "").strip())
                dependencies.append((f"{option} ({env_name})", available, "GitHub Checks input"))
        else:
            return []
    elif kind != "engine":
        return []

    if name == "api":
        mode = options.get("mode", "auto")
        if mode == "pytest" or (mode == "auto" and options.get("pytest_paths")):
            dependencies.append(("pytest", optional_deps.get("pytest", False), "pytest suite"))
        else:
            dependencies.append(("httpx", optional_deps.get("httpx", False), "HTTPX requests"))
    elif name == "playwright":
        uses_typescript = any(
            options.get(key) for key in ("ts_project_dir", "playwright_config", "ts_command")
        )
        if uses_typescript:
            command = options.get("ts_command") or ["npx"]
            available, executable = _command_is_available(command, base_dir=root_dir)
            dependencies.append((executable or "npx", available, "TypeScript runner"))
        else:
            dependencies.append(
                ("playwright", optional_deps.get("playwright", False), "Python browser runtime")
            )
            if optional_deps.get("playwright", False) and (
                not options.get("channel") or options.get("executable_path")
            ):
                browser = str(options.get("browser", "chromium"))
                dependencies.append(
                    (
                        f"{browser} browser binary",
                        _playwright_browser_available(options, root_dir),
                        "browser runtime",
                    )
                )
    elif name == "accessibility":
        uses_pa11y = options.get("mode") == "pa11y" or bool(options.get("pa11y_command"))
        if uses_pa11y:
            command = options.get("pa11y_command") or ["pa11y"]
            available, executable = _command_is_available(command, base_dir=root_dir)
            dependencies.append((executable or "pa11y", available, "Pa11y audit"))
        else:
            dependencies.append(
                ("playwright", optional_deps.get("playwright", False), "browser audit runtime")
            )
            if optional_deps.get("playwright", False) and (
                not options.get("channel") or options.get("executable_path")
            ):
                browser = str(options.get("browser", "chromium"))
                dependencies.append(
                    (
                        f"{browser} browser binary",
                        _playwright_browser_available(options, root_dir),
                        "browser audit runtime",
                    )
                )
    elif name == "k6":
        command = options.get("k6_command") or options.get("k6_binary") or "k6"
        available, executable = _command_is_available(command, base_dir=root_dir)
        dependencies.append((executable or "k6", available, "performance runner"))
    elif name == "evals" and (
        options.get("mode") == "promptfoo"
        or options.get("promptfoo_config")
        or options.get("promptfoo_command")
    ):
        command = options.get("promptfoo_command") or ["promptfoo"]
        available, executable = _command_is_available(command, base_dir=root_dir)
        dependencies.append((executable or "promptfoo", available, "Promptfoo evaluation"))
    elif name == "explore":
        uses_mobile = options.get("mode") == "mobile_swarm" or bool(options.get("mobile_ws_url"))
        if not uses_mobile:
            dependencies.append(
                ("playwright", optional_deps.get("playwright", False), "browser exploration")
            )
            if optional_deps.get("playwright", False) and (
                not options.get("channel") or options.get("executable_path")
            ):
                browser = str(options.get("browser", "chromium"))
                dependencies.append(
                    (
                        f"{browser} browser binary",
                        _playwright_browser_available(options, root_dir),
                        "browser exploration",
                    )
                )
    elif name == "mobile":
        uses_typescript = any(
            options.get(key) for key in ("ts_command", "ts_project_dir", "mobilewright_config")
        )
        if uses_typescript:
            command = options.get("ts_command") or ["npx"]
            available, executable = _command_is_available(command, base_dir=root_dir)
            dependencies.append((executable or "npx", available, "TypeScript runner"))
        else:
            command = options.get("mobilecli_binary") or "mobilecli"
            available, executable = _command_is_available(command, base_dir=root_dir)
            dependencies.append((executable or "mobilecli", available, "mobile device runner"))
    elif name in {"appium", "cypress", "robotframework", "selenium"}:
        command = options.get("command")
        if command:
            working_dir = root_dir / str(options.get("working_dir", "."))
            available, executable = _command_is_available(command, base_dir=working_dir)
            dependencies.append((executable or "configured command", available, "test runner"))
    elif options.get("command"):
        # External plugins can opt into this conventional command option without a QAMesh
        # dependency on their package. Only the executable is inspected; it is never run.
        available, executable = _command_is_available(options["command"], base_dir=root_dir)
        dependencies.append((executable or "configured command", available, "test runner"))

    return [
        {
            "name": dependency,
            "available": available,
            "required": True,
            "purpose": purpose,
        }
        for dependency, available, purpose in dependencies
    ]


def _validate_plugin_options(plugin: object, options: dict[str, Any]) -> list[dict[str, str]]:
    """Validate plugin options without returning values that could contain credentials."""
    try:
        validator = cast(Any, plugin).validate_config
        validator(options)
    except Exception as exc:
        errors_method = getattr(exc, "errors", None)
        if callable(errors_method):
            try:
                errors = cast(
                    list[dict[str, Any]],
                    errors_method(include_input=False, include_context=False),
                )
            except TypeError:
                errors = cast(list[dict[str, Any]], errors_method())
            return [
                {
                    "field": ".".join(str(part) for part in error.get("loc", ())) or "options",
                    "code": str(error.get("type", "invalid")),
                }
                for error in errors
            ] or [{"field": "options", "code": "invalid"}]
        return [{"field": "options", "code": type(exc).__name__}]
    return []


def _plugin_check_report(
    cfg: QAMeshConfig,
    registry: PluginRegistry,
    optional_deps: dict[str, bool],
    *,
    root_dir: Path,
    connectivity: bool = False,
) -> dict[str, Any]:
    """Build local, offline readiness checks for registered and configured plugins."""
    categories: dict[str, list[dict[str, Any]]] = {}
    for kind, registered, configured in (
        ("engine", registry.list_engines(), cfg.engines),
        ("notifier", registry.list_notifiers(), cfg.notifiers),
        ("provider", registry.list_providers(), cfg.providers),
    ):
        entries: list[dict[str, Any]] = []
        registered_names = {meta.name for meta in registered}
        for meta in registered:
            name = meta.name
            instance_cfg = configured.get(name)
            entry: dict[str, Any] = {
                "name": name,
                "registered": True,
                "configured": instance_cfg is not None,
                "enabled": bool(instance_cfg and instance_cfg.enabled),
                "configuration": "not_checked",
                "prerequisites": [],
                "issues": [],
            }
            if instance_cfg is None:
                entry["status"] = "not_configured"
            elif not instance_cfg.enabled:
                entry["status"] = "disabled"
            else:
                options = dict(instance_cfg.options)
                if (
                    kind == "provider"
                    and isinstance(instance_cfg, ProviderInstanceConfig)
                    and instance_cfg.model is not None
                ):
                    options.setdefault("model", instance_cfg.model)
                try:
                    plugin = (
                        registry.get_engine(name)
                        if kind == "engine"
                        else registry.get_notifier(name)
                        if kind == "notifier"
                        else registry.get_provider(name)
                    )
                    issues = _validate_plugin_options(plugin, options)
                    entry["configuration"] = "invalid" if issues else "valid"
                    entry["issues"] = issues
                    prerequisites = _plugin_prerequisites(
                        kind,
                        name,
                        options,
                        optional_deps,
                        root_dir,
                    )
                    entry["prerequisites"] = prerequisites
                    missing = [item["name"] for item in prerequisites if not item["available"]]
                    if issues:
                        entry["status"] = "needs_attention"
                    elif missing:
                        entry["status"] = "needs_attention"
                        entry["issues"] = [
                            {"field": "runtime", "code": f"missing prerequisite: {item}"}
                            for item in missing
                        ]
                    else:
                        entry["status"] = "ready"
                except PluginRegistryError:
                    entry["configuration"] = "unavailable"
                    entry["status"] = "needs_attention"
                    entry["issues"] = [{"field": "plugin", "code": "not_registered"}]
            entries.append(entry)

        for name, instance_cfg in configured.items():
            if name in registered_names:
                continue
            entries.append(
                {
                    "name": name,
                    "registered": False,
                    "configured": True,
                    "enabled": instance_cfg.enabled,
                    "configuration": "unavailable",
                    "prerequisites": [],
                    "status": "needs_attention" if instance_cfg.enabled else "disabled",
                    "issues": (
                        [{"field": "plugin", "code": "not_registered"}]
                        if instance_cfg.enabled
                        else []
                    ),
                }
            )
        categories[f"{kind}s"] = entries

    connectivity_summary = {"passed": 0, "failed": 0, "unsupported": 0, "not_run": 0}
    if connectivity:
        for entry in categories["notifiers"]:
            if not entry["enabled"]:
                continue
            if entry["configuration"] != "valid":
                result = {
                    "status": "not_run",
                    "operation": "read_api",
                    "detail": "configuration_invalid",
                    "duration_ms": 0,
                }
            else:
                instance_cfg = cfg.notifiers.get(entry["name"])
                result = (
                    check_notifier_connectivity(entry["name"], dict(instance_cfg.options))
                    if instance_cfg is not None
                    else {
                        "status": "not_run",
                        "operation": "read_api",
                        "detail": "configuration_unavailable",
                        "duration_ms": 0,
                    }
                )
            entry["connectivity"] = result
            result_status = str(result["status"])
            if result_status in connectivity_summary:
                connectivity_summary[result_status] += 1

    active_entries = [
        entry for entries in categories.values() for entry in entries if entry["enabled"]
    ]
    attention_count = sum(entry["status"] == "needs_attention" for entry in active_entries)
    readiness_status = (
        "needs_attention" if attention_count else "ready" if active_entries else "not_configured"
    )
    registered_count = sum(
        entry["registered"] for entries in categories.values() for entry in entries
    )
    return {
        "status": readiness_status,
        "network_checks": "completed" if connectivity else "not_run",
        **({"connectivity_summary": connectivity_summary} if connectivity else {}),
        "summary": {
            "registered": registered_count,
            "configured_enabled": len(active_entries),
            "ready": sum(entry["status"] == "ready" for entry in active_entries),
            "needs_attention": attention_count,
            "not_configured": sum(
                entry["status"] == "not_configured"
                for entries in categories.values()
                for entry in entries
            ),
            "disabled": sum(
                entry["status"] == "disabled"
                for entries in categories.values()
                for entry in entries
            ),
        },
        **categories,
    }


def _parse_engine_options(
    option_args: list[str] | None,
    scenario: str | None,
) -> dict[str, dict[str, object]] | None:
    overrides: dict[str, dict[str, object]] = {}
    if scenario is not None:
        overrides.setdefault("dummy", {})["scenario"] = scenario

    for expr in option_args or []:
        if "=" not in expr:
            raise ValueError(f"Invalid --option '{expr}'. Expected format: engine.key=value")
        lhs, _, raw_val = expr.partition("=")
        if "." not in lhs:
            raise ValueError(f"Invalid --option '{expr}'. Expected format: engine.key=value")
        engine_name, _, key = lhs.partition(".")
        if not engine_name or not key:
            raise ValueError(f"Invalid --option '{expr}'. Expected format: engine.key=value")
        try:
            parsed_val: object = yaml.safe_load(raw_val)
        except yaml.YAMLError:
            parsed_val = raw_val
        overrides.setdefault(engine_name, {})[key] = parsed_val

    return overrides or None


def _render_report(
    *,
    report_format: str,
    run_report: Any,
    events: Any = None,
    cfg: QAMeshConfig | None = None,
    store: SQLiteStore | None = None,
    root_dir: Path | None = None,
    junit_warn_as: Literal["failure", "skipped"] | None = None,
    requirements_inventory: Any = None,
) -> str:
    fmt = report_format.lower()
    if fmt not in _REPORT_FORMATS:
        allowed = ", ".join(sorted(_REPORT_FORMATS))
        raise ValueError(f"Unsupported report format '{report_format}'. Choose from: {allowed}")
    if junit_warn_as is not None and fmt != "junit":
        raise ValueError("--junit-warn-as is only valid with --report-format junit.")
    if fmt == "json":
        return json.dumps(run_report.model_dump(mode="json"), indent=2, default=str)
    if fmt == "markdown":
        return format_run_report_markdown(run_report)
    if fmt == "junit":
        return format_junit_xml(run_report.run, events or (), warn_as=junit_warn_as)
    if fmt == "sarif":
        return format_sarif(run_report.run, events or ())
    if fmt == "html":
        if store is not None and cfg is not None:
            return build_standalone_html_from_store(
                store,
                project_name=cfg.project_name,
                environment=cfg.environment,
                config_redacted=redact_secrets(cfg.model_dump(mode="json")),
                limit=30,
                run_id=run_report.run.run_id,
                artifacts_dir=cfg.execution.artifacts_dir,
                root_dir=root_dir,
                requirements_inventory=requirements_inventory,
            )
        redacted_cfg = redact_secrets(cfg.model_dump(mode="json")) if cfg is not None else None
        return format_run_report_html(
            run_report,
            events=events,
            config_redacted=redacted_cfg,
            artifacts_dir=cfg.execution.artifacts_dir if cfg is not None else None,
            root_dir=root_dir,
        )
    return format_run_report_text(run_report)


@app.command()
def version() -> None:
    """Display the installed QAMesh version."""
    typer.echo(f"qamesh {__version__}")


@app.command()
def doctor(
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    plugins: Annotated[
        bool,
        typer.Option("--plugins", help="Validate enabled plugin config and local prerequisites."),
    ] = False,
    connectivity: Annotated[
        bool,
        typer.Option(
            "--connectivity",
            help="Run opt-in read-only GET checks for supported notifier services.",
        ),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit diagnostics as JSON."),
    ] = False,
) -> None:
    """Check Python environment, configuration validity, SQLite store, and engines."""
    optional_deps = _optional_dependency_status(
        root_dir=config.resolve().parent if config is not None else Path.cwd()
    )
    remediation = _build_remediation_hints(optional_deps)
    a11y_scanner = "axe-core" if optional_deps["axe_core"] else "qamesh-builtin-wcag"
    checks: dict[str, Any] = {
        "qamesh_version": __version__,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "config_file": str(find_config_file()) if config is None else str(config),
        "optional_dependencies": optional_deps,
        "accessibility_scanner": a11y_scanner,
        "remediation": remediation,
    }

    healthy = True
    plugin_attention = False
    store: SQLiteStore | None = None
    try:
        cfg, registry, store = _load_runtime(config)
        store.initialize()
        checks["config_valid"] = True
        checks["storage_ready"] = True
        checks["sqlite_path"] = str(cfg.storage.sqlite_path)
        checks["registered_engines"] = [meta.name for meta in registry.list_engines()]
        checks["registered_notifiers"] = [meta.name for meta in registry.list_notifiers()]
        checks["registered_providers"] = [
            {
                "name": meta.name,
                "provider_type": meta.provider_type,
                "enabled": (
                    cfg.providers[meta.name].enabled if meta.name in cfg.providers else False
                ),
            }
            for meta in registry.list_providers()
        ]
        if plugins or connectivity:
            plugin_root = config.resolve().parent if config is not None else Path.cwd()
            plugin_readiness = _plugin_check_report(
                cfg,
                registry,
                optional_deps,
                root_dir=plugin_root,
                connectivity=connectivity,
            )
            checks["plugin_readiness"] = plugin_readiness
            plugin_attention = plugin_readiness["status"] == "needs_attention"
            if connectivity:
                plugin_attention = (
                    plugin_attention or plugin_readiness["connectivity_summary"]["failed"] > 0
                )
            if plugin_attention:
                healthy = False
    except (ConfigError, PluginRegistryError, StorageError) as exc:
        healthy = False
        checks["error"] = redact_text(str(exc))
    finally:
        if store is not None:
            store.close()

    checks["status"] = (
        "error" if "error" in checks else "needs_attention" if plugin_attention else "ok"
    )

    if json_output:
        _print_json(checks)
    else:
        typer.echo(f"QAMesh Doctor ({checks['status'].upper()})")
        typer.echo(f"  qamesh:  {checks['qamesh_version']}")
        typer.echo(f"  python:  {checks['python_version']}")
        typer.echo(f"  config:  {checks['config_file']}")
        deps_str = " ".join(
            f"{name}={'ok' if avail else 'missing'}" for name, avail in optional_deps.items()
        )
        typer.echo(f"  extras:  {deps_str}")
        typer.echo(f"  a11y:    active scanner = {a11y_scanner}")
        if remediation:
            typer.echo("  hints:")
            for dep_name, hint in remediation.items():
                typer.echo(f"    - {dep_name}: {hint}")
        if healthy:
            typer.echo(f"  sqlite:  {checks['sqlite_path']}")
            engines = ", ".join(checks["registered_engines"]) or "(none)"
            typer.echo(f"  engines: {engines}")
            notifiers = ", ".join(checks["registered_notifiers"]) or "(none)"
            typer.echo(f"  notifiers: {notifiers}")
            providers = (
                ", ".join(
                    f"{p['name']}({'enabled' if p['enabled'] else 'disabled'})"
                    for p in checks.get("registered_providers", [])
                )
                or "(none)"
            )
            typer.echo(f"  providers: {providers}")
        else:
            if "error" in checks:
                typer.echo(f"  error:   {checks['error']}", err=True)
            else:
                typer.echo(
                    "  plugin checks need attention; see the readiness details below",
                    err=True,
                )
        if (plugins or connectivity) and "plugin_readiness" in checks:
            plugin_report = checks["plugin_readiness"]
            typer.echo(
                "  plugins: "
                f"{plugin_report['summary']['ready']} ready, "
                f"{plugin_report['summary']['needs_attention']} need attention, "
                f"{plugin_report['summary']['not_configured']} not configured; "
                + (
                    "read-only connectivity checks complete"
                    if connectivity
                    else "network checks not run"
                )
            )
            if connectivity:
                summary = plugin_report["connectivity_summary"]
                typer.echo(
                    "  connectivity: "
                    f"{summary['passed']} passed, {summary['failed']} failed, "
                    f"{summary['unsupported']} unsupported, {summary['not_run']} not run"
                )
            for category in ("engines", "notifiers", "providers"):
                for item in plugin_report[category]:
                    if not item["configured"] and item["status"] != "needs_attention":
                        continue
                    typer.echo(
                        f"    {category[:-1] if category != 'notifiers' else 'notifier'} "
                        f"{item['name']}: {item['status']}"
                    )
                    if "connectivity" in item:
                        probe = item["connectivity"]
                        typer.echo(f"      connectivity: {probe['status']} ({probe['detail']})")
                    for issue in item["issues"]:
                        typer.echo(f"      - {issue['field']}: {issue['code']}")

    if not healthy:
        raise typer.Exit(code=2)


@app.command("validate-config")
def validate_config_cmd(
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit redacted validated config as JSON."),
    ] = False,
) -> None:
    """Validate QAMesh YAML configuration and display redacted settings."""
    try:
        cfg = load_config(config_path=config)
    except ConfigError as exc:
        typer.echo(f"Configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    redacted = redact_secrets(cfg.model_dump(mode="json"))
    if json_output:
        _print_json({"valid": True, "config": redacted})
    else:
        typer.echo(f"Configuration valid for project '{cfg.project_name}' ({cfg.environment}).")
        typer.echo(f"  SQLite DB:     {cfg.storage.sqlite_path}")
        typer.echo(f"  Artifacts Dir: {cfg.execution.artifacts_dir}")


@engines_app.command("list")
def list_engines_cmd(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit registered engines as JSON."),
    ] = False,
) -> None:
    """List all discovered engine adapters."""
    try:
        registry = build_default_registry(load_entrypoints=True)
    except PluginRegistryError as exc:
        typer.echo(f"Plugin discovery error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    engines = registry.list_engines()
    if json_output:
        _print_json([meta.model_dump(mode="json") for meta in engines])
        return

    if not engines:
        typer.echo("No engines registered.")
        return

    for meta in engines:
        caps = ", ".join(sorted(c.value for c in meta.capabilities))
        typer.echo(
            f"{meta.name} (v{meta.version}) [layer={meta.layer.value}] "
            f"- {meta.description} (capabilities: {caps})"
        )


@notifiers_app.command("list")
def list_notifiers_cmd(
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit registered notifiers as JSON."),
    ] = False,
) -> None:
    """List all discovered notification plugins."""
    try:
        registry = build_default_registry(load_entrypoints=True)
    except PluginRegistryError as exc:
        typer.echo(f"Plugin discovery error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    notifiers = registry.list_notifiers()
    if json_output:
        _print_json([meta.model_dump(mode="json") for meta in notifiers])
        return

    if not notifiers:
        typer.echo("No notifiers registered.")
        return

    for meta in notifiers:
        typer.echo(f"{meta.name} (v{meta.version}) - {meta.description}")


@notifiers_app.command("check-mappings")
def check_notifier_mappings_cmd(
    run_id: Annotated[str, typer.Argument(help="Persisted QAMesh run ID to inspect.")],
    notifier: Annotated[
        Literal["testrail", "xray"],
        typer.Option("--notifier", help="Test-management notifier whose mappings to check."),
    ],
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit mapping diagnostics as JSON."),
    ] = False,
) -> None:
    """Check stored test IDs, unmapped cases, duplicates, and TestRail ID syntax locally."""
    store: SQLiteStore | None = None
    try:
        cfg = load_config(config_path=config)
        notifier_cfg = cfg.notifiers.get(notifier)
        if notifier_cfg is None:
            raise ValueError(f"Notifier '{notifier}' is not configured in qamesh.yaml")
        options = notifier_cfg.options
        if notifier == "testrail":
            direct_key, map_key, integer_ids = "testrail_case_id", "case_id_map", True
        else:
            direct_key, map_key, integer_ids = "xray_test_key", "test_key_map", False
        id_map = options.get(map_key, {})
        if not isinstance(id_map, dict):
            raise ValueError(f"notifiers.{notifier}.options.{map_key} must be a mapping")

        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        run_record = store.get_run(run_id)
        if run_record is None:
            raise ValueError(f"QAMesh run '{run_id}' was not found")
        diagnostics = check_mappings(
            store.list_events(run_id),
            direct_metadata_key=direct_key,
            id_map=id_map,
            require_integer_ids=integer_ids,
        )
        report = {"notifier": notifier, "run_id": run_id, **diagnostics}
    except (ConfigError, StorageError, ValueError) as exc:
        typer.echo(f"Mapping check failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json(report)
    else:
        readiness = "READY" if diagnostics["ready"] else "NOT READY"
        typer.echo(f"{notifier} mapping check for run {run_id}: {readiness}")
        typer.echo(
            f"  events={diagnostics['total_events']} mapped={diagnostics['mapped_events']} "
            f"unmapped={len(diagnostics['unmapped_tests'])} "
            f"duplicates={len(diagnostics['duplicate_external_ids'])} "
            f"invalid_ids={len(diagnostics['invalid_integer_ids'])}"
        )
        for test_case in diagnostics["unmapped_tests"]:
            typer.echo(f"  unmapped: {test_case}")
        for external_id, tests in diagnostics["duplicate_external_ids"].items():
            typer.echo(f"  duplicate ID {external_id}: {', '.join(tests)}")
        for test_case, external_id in diagnostics["invalid_integer_ids"].items():
            typer.echo(f"  invalid TestRail case ID for {test_case}: {external_id}")

    if not diagnostics["ready"]:
        raise typer.Exit(code=1)


@testrail_app.command("create-run")
def create_testrail_run_cmd(
    qamesh_run_id: Annotated[
        str,
        typer.Option("--qamesh-run-id", help="Stored QAMesh run whose mapped cases to include."),
    ],
    project_id: Annotated[int, typer.Option("--project-id", min=1)],
    suite_id: Annotated[int, typer.Option("--suite-id", min=1)],
    name: Annotated[
        str | None,
        typer.Option("--name", help="TestRail run title; defaults to the QAMesh project and run."),
    ] = None,
    description: Annotated[
        str | None,
        typer.Option("--description", help="Optional TestRail run description."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit the created run ID and selected cases as JSON."),
    ] = False,
) -> None:
    """Create a TestRail run for explicitly mapped cases from one stored QAMesh run."""
    store: SQLiteStore | None = None
    try:
        cfg = load_config(config_path=config)
        notifier_cfg = cfg.notifiers.get("testrail")
        if notifier_cfg is None:
            raise ValueError("Notifier 'testrail' is not configured in qamesh.yaml")
        raw_options = notifier_cfg.options
        credentials = TestRailCredentials.model_validate(
            {
                key: raw_options[key]
                for key in ("base_url", "username", "api_key", "timeout_seconds")
                if key in raw_options
            }
        )
        case_id_map = raw_options.get("case_id_map", {})
        if not isinstance(case_id_map, dict):
            raise ValueError("notifiers.testrail.options.case_id_map must be a mapping")

        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        run_record = store.get_run(qamesh_run_id)
        if run_record is None:
            raise ValueError(f"QAMesh run '{qamesh_run_id}' was not found")
        events = store.list_events(qamesh_run_id)
        diagnostics = check_mappings(
            events,
            direct_metadata_key="testrail_case_id",
            id_map=case_id_map,
            require_integer_ids=True,
        )
        if not diagnostics["ready"]:
            report = {"created": False, "run_id": qamesh_run_id, **diagnostics}
            if json_output:
                _print_json(report)
            else:
                typer.echo("TestRail run not created because mappings are not ready.", err=True)
                typer.echo(json.dumps(diagnostics, indent=2, default=str), err=True)
            raise typer.Exit(code=1)

        case_ids = sorted(
            {
                int(
                    resolve_external_id(
                        event,
                        direct_metadata_key="testrail_case_id",
                        id_map=case_id_map,
                    )
                    or "0"
                )
                for event in events
            }
        )
        selected_suites = sorted({event.suite_name for event in events})
        run_name = name or f"QAMesh {run_record.project_name} {qamesh_run_id}"
        run_description = description or (
            f"QAMesh run {qamesh_run_id}; environment {run_record.environment}; "
            f"trace {run_record.trace_id}; suites {', '.join(selected_suites)}"
        )
        testrail_run_id = create_testrail_run(
            credentials,
            project_id=project_id,
            suite_id=suite_id,
            name=run_name,
            description=run_description,
            case_ids=case_ids,
        )
    except (ConfigError, StorageError, ValueError, NotifierDeliveryError) as exc:
        typer.echo(f"TestRail run creation failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    report = {
        "created": True,
        "qamesh_run_id": qamesh_run_id,
        "testrail_run_id": testrail_run_id,
        "project_id": project_id,
        "suite_id": suite_id,
        "name": run_name,
        "case_ids": case_ids,
    }
    if json_output:
        _print_json(report)
    else:
        typer.echo(
            f"Created TestRail run {testrail_run_id} with {len(case_ids)} mapped cases. "
            "Set notifiers.testrail.options.run_id to this ID to publish results."
        )


@app.command()
def run(
    engine: Annotated[
        list[str] | None,
        typer.Option("--engine", "-e", help="Engine name to execute (repeatable)."),
    ] = None,
    suite: Annotated[
        str,
        typer.Option("--suite", "-s", help="Logical test suite name."),
    ] = "default",
    filter_expr: Annotated[
        list[str] | None,
        typer.Option("--filter", "-k", help="Case-insensitive test name substring filter."),
    ] = None,
    scenario: Annotated[
        str | None,
        typer.Option("--scenario", help="Scenario override passed to dummy engine."),
    ] = None,
    option: Annotated[
        list[str] | None,
        typer.Option(
            "--option",
            "-o",
            help="Engine option override in engine.key=value form (repeatable).",
        ),
    ] = None,
    trace_id: Annotated[
        str | None,
        typer.Option("--trace-id", help="Optional 32-hex W3C trace ID to correlate runs."),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option(
            "--timeout",
            min=0.1,
            help="Overall execution timeout in seconds (clamped by policy bounds).",
        ),
    ] = None,
    report_format: Annotated[
        str,
        typer.Option(
            "--report-format",
            help=("Report format when saving --report-out (text|markdown|json|html|junit|sarif)."),
        ),
    ] = "text",
    junit_warn_as: Annotated[
        Literal["failure", "skipped"] | None,
        typer.Option(
            "--junit-warn-as",
            help="Map QAMesh warn events to JUnit failure or skipped when warnings exist.",
        ),
    ] = None,
    report_out: Annotated[
        Path | None,
        typer.Option("--report-out", help="Write deterministic run report to file."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit normalized run and events as JSON."),
    ] = False,
) -> None:
    """Execute one or more registered engines and persist events to SQLite."""
    store: SQLiteStore | None = None
    run_report: Any = None
    rendered_report: str | None = None
    try:
        overrides = _parse_engine_options(option, scenario)
        if report_format.lower() not in _REPORT_FORMATS:
            allowed = ", ".join(sorted(_REPORT_FORMATS))
            raise ValueError(f"Unsupported report format '{report_format}'. Choose from: {allowed}")
        cfg, registry, store = _load_runtime(config)
        resolved_timeout = (
            ExecutionPolicy(
                default_timeout_seconds=cfg.execution.default_timeout_seconds,
            ).resolve_timeout(timeout)
            if timeout is not None
            else None
        )
        runner = ExecutionRunner(config=cfg, registry=registry, store=store)

        run_record, events = runner.run(
            engines=engine,
            suite_name=suite,
            test_filters=tuple(filter_expr or ()),
            timeout_seconds=resolved_timeout,
            engine_options_override=overrides,
            trace_id=trace_id,
        )
        release_policy = ReleaseGatePolicy.model_validate(cfg.release_policy)
        run_report = build_run_report(run_record, events, release_policy=release_policy)
        if report_out is not None:
            root_dir = config.resolve().parent if config is not None else Path.cwd()
            rendered_report = _render_report(
                report_format=report_format,
                run_report=run_report,
                events=events,
                cfg=cfg,
                store=store,
                root_dir=root_dir,
                junit_warn_as=junit_warn_as,
            )
    except KeyboardInterrupt as exc:
        if json_output:
            _print_json({"error": "Execution interrupted by user", "status": "interrupted"})
        else:
            typer.echo("Execution interrupted by user; persisted partial run state.", err=True)
        raise typer.Exit(code=130) from exc
    except (
        ConfigError,
        PluginRegistryError,
        ExecutionRunnerError,
        StorageError,
        ValueError,
    ) as exc:
        if json_output:
            _print_json({"error": redact_text(str(exc))})
        else:
            typer.echo(f"Execution failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if report_out is not None and rendered_report is not None:
        report_out.parent.mkdir(parents=True, exist_ok=True)
        report_out.write_text(rendered_report, encoding="utf-8")

    if json_output:
        _print_json(
            {
                "run": redact_run(run_record).model_dump(mode="json"),
                "events": [
                    redact_event(ev, sanitize_paths=True).model_dump(mode="json") for ev in events
                ],
            }
        )
    else:
        typer.echo(format_run_report_text(run_report))

    if run_record.status == RunStatus.FAILED:
        raise typer.Exit(code=1)
    if run_record.status == RunStatus.ERROR:
        raise typer.Exit(code=2)


@app.command("import")
def import_results_cmd(
    format_name: Annotated[
        str,
        typer.Option(
            "--format",
            help="Result format: junit, trx, playwright, allure, or cucumber.",
        ),
    ],
    inputs: Annotated[
        list[str],
        typer.Option("--input", help="Input file or glob; repeat to add more patterns."),
    ],
    suite: Annotated[str, typer.Option("--suite", help="Logical suite name.")],
    run_id: Annotated[
        str | None,
        typer.Option("--run-id", help="Stable run ID (defaults to CI_RUN_ID or a new ID)."),
    ] = None,
    max_file_size_mb: Annotated[
        int,
        typer.Option("--max-file-size-mb", min=1, max=500, help="Maximum input file size."),
    ] = 50,
    attach_source: Annotated[
        bool,
        typer.Option("--attach-source", help="Attach each original report as evidence."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Validate and count results without writing SQLite."),
    ] = False,
    no_fail_on_test_failure: Annotated[
        bool,
        typer.Option(
            "--no-fail-on-test-failure",
            help="Return success even when imported tests failed or errored.",
        ),
    ] = False,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
) -> None:
    """Import JUnit, TRX, Playwright, Allure, or Cucumber results into SQLite history."""
    store: SQLiteStore | None = None
    try:
        if not inputs:
            raise ImportErrorBase("At least one --input is required")
        cfg = load_config(config_path=config)
        importer = build_importer_registry().get(format_name)
        matched: list[Path] = []
        for pattern in inputs:
            raw_path = Path(pattern)
            if raw_path.is_dir() and format_name.lower() == "allure":
                candidates = [str(item) for item in raw_path.rglob("*-result.json")]
            else:
                candidates = (
                    [str(raw_path)] if raw_path.is_file() else glob.glob(pattern, recursive=True)
                )
            matched.extend(Path(item) for item in candidates if Path(item).is_file())
        source_files = sorted({item.resolve() for item in matched}, key=lambda item: str(item))
        if not source_files:
            raise ImportErrorBase("No input files matched the supplied --input pattern(s)")

        effective_run_id = (run_id or os.environ.get("CI_RUN_ID") or uuid.uuid4().hex).strip()
        if not effective_run_id:
            raise ImportErrorBase("--run-id must not be empty")
        if not suite.strip():
            raise ImportErrorBase("--suite must not be empty")
        context = ImportContext(
            run_id=effective_run_id,
            trace_id=hashlib.sha256(effective_run_id.encode("utf-8")).hexdigest()[:32],
            project_name=cfg.project_name,
            environment=cfg.environment,
            suite_name=suite,
            max_file_size=max_file_size_mb * 1024 * 1024,
        )
        events: list[EventSchemaV1] = []
        workspace = (config.resolve().parent if config is not None else Path.cwd()).resolve()
        for source in source_files:
            result = importer.parse(source, context)
            parsed_events = result.events
            if attach_source:
                try:
                    source.relative_to(workspace)
                except ValueError as exc:
                    raise ImportErrorBase(
                        f"--attach-source requires inputs inside the workspace: {source}"
                    ) from exc
                digest = _sha256_file(source)
                source_media_type = (
                    "application/xml"
                    if format_name.lower() == "junit"
                    else "application/vnd.microsoft.visualstudio.testresults.trx"
                    if format_name.lower() == "trx"
                    else "application/json"
                )
                parsed_events = [
                    event.model_copy(
                        update={
                            "evidence": [
                                *event.evidence,
                                EvidenceRef(
                                    evidence_id=hashlib.sha256(
                                        f"{event.event_id}:source:{digest}".encode()
                                    ).hexdigest()[:32],
                                    kind=EvidenceKind.ARTIFACT,
                                    path=str(source),
                                    media_type=source_media_type,
                                    sha256=digest,
                                    description=f"Original {format_name.upper()} report",
                                    metadata={"imported_from": format_name.lower()},
                                ),
                            ]
                        }
                    )
                    for event in parsed_events
                ]
            events.extend(parsed_events)
        if not events:
            raise ImportErrorBase("No test events were parsed")

        now = datetime.now(UTC)
        started = min(event.started_at for event in events)
        ended = max(event.ended_at for event in events)
        errors = sum(event.status.value == "error" for event in events)
        failures = sum(event.status.value == "failed" for event in events)
        skipped = sum(event.status.value == "skipped" for event in events)
        run_status = (
            RunStatus.ERROR if errors else (RunStatus.FAILED if failures else RunStatus.PASSED)
        )
        imported_run = RunRecord(
            run_id=effective_run_id,
            project_name=cfg.project_name,
            environment=cfg.environment,
            engines=[importer.format_name],
            status=run_status,
            trace_id=context.trace_id,
            started_at=started,
            ended_at=ended if ended >= started else now,
            duration_ms=round(max(0.0, (ended - started).total_seconds() * 1000.0), 3),
            total_events=len(events),
            passed_events=sum(event.status.value == "passed" for event in events),
            failed_events=failures,
            skipped_events=skipped,
            error_events=errors,
            metadata={
                "imported_from": importer.format_name,
                "source_files": len(source_files),
                "suite": suite,
            },
        )
        if dry_run:
            typer.echo(
                f"Validated {len(source_files)} {importer.format_name} file(s): "
                f"{len(events)} events, passed={imported_run.passed_events}, "
                f"failed={failures}, error={errors}, skipped={skipped}, "
                f"warn={sum(event.status.value == 'warn' for event in events)}."
            )
        else:
            store = SQLiteStore(cfg.storage.sqlite_path)
            store.initialize()
            existing = store.get_run(effective_run_id)
            if existing is None:
                store.create_run(imported_run)
            else:
                store.update_run(imported_run)
            store.save_events(events, upsert=True)
            typer.echo(
                f"Imported {len(events)} event(s) from {len(source_files)} file(s) "
                f"into run {effective_run_id}: passed={imported_run.passed_events}, "
                f"failed={failures}, error={errors}, skipped={skipped}, "
                f"warn={sum(event.status.value == 'warn' for event in events)}."
            )
    except (ConfigError, StorageError, ImportErrorBase, ValueError, OSError) as exc:
        typer.echo(f"Import failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()
    if not dry_run and not no_fail_on_test_failure and (failures or errors):
        raise typer.Exit(code=1)


@requirements_app.command("sync-jira")
def sync_jira_requirements_cmd(
    project: Annotated[str, typer.Option("--project", help="Jira project key, such as QAM.")],
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Inventory snapshot output path (.json)."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
) -> None:
    """Read a complete Jira project inventory and save it as an offline snapshot."""
    jira_url = os.environ.get("QAMESH_JIRA_URL", "").strip()
    jira_token = os.environ.get("QAMESH_JIRA_TOKEN", "").strip()
    jira_email = os.environ.get("QAMESH_JIRA_EMAIL", "").strip() or None
    if not jira_url or not jira_token:
        typer.echo(
            "Set QAMESH_JIRA_URL and QAMESH_JIRA_TOKEN before syncing Jira requirements.",
            err=True,
        )
        raise typer.Exit(code=2)
    client: JiraRequirementClient | None = None
    try:
        cfg = load_config(config_path=config)
        target = (
            output
            or cfg.requirements_inventory
            or Path(f".qamesh/requirements-{project.strip().lower()}.json")
        )
        if target.suffix.lower() != ".json":
            raise ValueError("Jira inventory snapshots must use a .json file")
        client = JiraRequirementClient(jira_url, jira_token, email=jira_email)
        inventory = client.fetch_inventory(project)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(inventory.model_dump(mode="json"), indent=2),
            encoding="utf-8",
        )
    except (ConfigError, RuntimeError, ValueError, OSError) as exc:
        typer.echo(f"Jira requirements sync failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if client is not None:
            client.close()
    typer.echo(
        f"Saved {len(inventory.items)} Jira requirements from {inventory.project} to {target}."
    )


@runs_app.command("list")
def list_runs_cmd(
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", min=1, max=200, help="Maximum runs to display."),
    ] = 20,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit stored runs as JSON."),
    ] = False,
) -> None:
    """List recent runs persisted in SQLite."""
    store: SQLiteStore | None = None
    try:
        cfg = load_config(config_path=config)
        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        store.recover_stale_runs()
        runs = store.list_runs(limit=limit)
    except (ConfigError, StorageError) as exc:
        typer.echo(f"Failed to list runs: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json([r.model_dump(mode="json") for r in runs])
        return

    if not runs:
        typer.echo("No runs found.")
        return

    for r in runs:
        engines = ",".join(r.engines)
        typer.echo(
            f"{r.run_id}  {r.status.value:<8}  engines={engines}  trace={r.trace_id[:12]}  "
            f"total={r.total_events} passed={r.passed_events} failed={r.failed_events} "
            f"started={r.started_at.isoformat()}"
        )


@runs_app.command("merge")
def merge_runs_cmd(
    input_patterns: Annotated[
        list[str],
        typer.Option("--input", help="Shard SQLite file or glob; repeat for more patterns."),
    ],
    out: Annotated[Path, typer.Option("--out", help="Merged SQLite database path.")],
    suite: Annotated[str, typer.Option("--suite", help="Merged release suite label.")],
    combined_run: Annotated[
        bool,
        typer.Option(
            "--combined-run",
            help="Create an umbrella RunRecord while preserving every shard run.",
        ),
    ] = False,
) -> None:
    """Validate shard stores and atomically merge runs, events, and evidence."""
    try:
        paths: list[Path] = []
        for pattern in input_patterns:
            candidate = Path(pattern)
            matches = (
                [str(candidate)] if candidate.is_file() else glob.glob(pattern, recursive=True)
            )
            paths.extend(Path(item) for item in matches if Path(item).is_file())
        result = merge_databases(paths, out, suite=suite, combined_run=combined_run)
    except (StorageError, OSError, ValueError) as exc:
        typer.echo(f"Merge failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(
        f"Merged {len(paths)} shard database(s) into {out}: "
        f"{result['runs']} runs, {result['events']} events, {result['artifacts']} evidence files."
    )
    if result.get("combined_run_id"):
        typer.echo(f"Combined run: {result['combined_run_id']}")


@runs_app.command("prune")
def prune_runs_cmd(
    keep_last: Annotated[
        int,
        typer.Option("--keep-last", min=0, help="Always keep this many newest runs."),
    ] = 30,
    max_age_days: Annotated[
        int,
        typer.Option("--max-age-days", min=0, help="Keep runs newer than this many days."),
    ] = 30,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run/--apply", help="Preview (default) or apply retention cleanup."),
    ] = True,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
) -> None:
    """Preview or apply run and orphaned artifact retention."""
    try:
        cfg = load_config(config_path=config)
        root = config.resolve().parent if config is not None else Path.cwd()
        artifacts = cfg.execution.artifacts_dir
        if not artifacts.is_absolute():
            artifacts = root / artifacts
        summary = prune_runs(
            cfg.storage.sqlite_path
            if cfg.storage.sqlite_path.is_absolute()
            else root / cfg.storage.sqlite_path,
            artifacts_dir=artifacts,
            keep_last=keep_last,
            max_age_days=max_age_days,
            dry_run=dry_run,
        )
    except (ConfigError, StorageError, OSError, ValueError) as exc:
        typer.echo(f"Prune failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    action = "Would remove" if dry_run else "Removed"
    typer.echo(
        f"{action} {summary['runs']} run(s), {summary['events']} event(s), "
        f"and {summary['artifact_dirs']} artifact directory(ies)."
    )
    run_ids = summary.get("run_ids")
    if isinstance(run_ids, list):
        for run_id in run_ids:
            typer.echo(f"run: {run_id}")
    artifact_paths = summary.get("artifact_paths")
    if isinstance(artifact_paths, list):
        for path in artifact_paths:
            typer.echo(f"artifact directory: {path}")


@runs_app.command("recover")
def recover_runs_cmd(
    max_age_seconds: Annotated[
        float | None,
        typer.Option(
            "--max-age-seconds",
            min=1.0,
            help="Also mark older 'running' runs without live PID metadata as interrupted.",
        ),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit recovered run records as JSON."),
    ] = False,
) -> None:
    """Reconcile orphaned 'running' runs into 'interrupted' status."""
    store: SQLiteStore | None = None
    try:
        cfg = load_config(config_path=config)
        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        recovered = store.recover_stale_runs(max_age_seconds=max_age_seconds)
    except (ConfigError, StorageError) as exc:
        typer.echo(f"Failed to recover stale runs: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json([r.model_dump(mode="json") for r in recovered])
        return

    if not recovered:
        typer.echo("No orphaned running runs found.")
        return

    for r in recovered:
        typer.echo(
            f"Recovered {r.run_id} -> {r.status.value} "
            f"(events={r.total_events}, trace={r.trace_id})"
        )


@runs_app.command("show")
def show_run_cmd(
    run_id: Annotated[str, typer.Argument(help="Run ID to inspect.")],
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit run and its events as JSON."),
    ] = False,
) -> None:
    """Show a persisted run and all of its standardized events and evidence."""
    store: SQLiteStore | None = None
    try:
        cfg = load_config(config_path=config)
        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        store.recover_stale_runs()
        run_record = store.get_run(run_id)
        if run_record is None:
            typer.echo(f"Run '{run_id}' not found.", err=True)
            raise typer.Exit(code=2)
        events = load_run_events(store, run_record)
    except (ConfigError, StorageError) as exc:
        typer.echo(f"Failed to load run '{run_id}': {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json(
            {
                "run": redact_run(run_record).model_dump(mode="json"),
                "events": [
                    redact_event(ev, sanitize_paths=True).model_dump(mode="json") for ev in events
                ],
            }
        )
        return

    typer.echo(f"Run:     {run_record.run_id} ({run_record.status.value.upper()})")
    typer.echo(f"Project: {run_record.project_name} [{run_record.environment}]")
    typer.echo(f"Trace:   {run_record.trace_id}")
    typer.echo(f"Engines: {', '.join(run_record.engines)}")
    typer.echo(
        f"Counts:  total={run_record.total_events} passed={run_record.passed_events} "
        f"failed={run_record.failed_events} skipped={run_record.skipped_events} "
        f"error={run_record.error_events}"
    )
    typer.echo("Events:")
    for raw_ev in events:
        ev = redact_event(raw_ev, sanitize_paths=True)
        raw_tp = ev.metadata.get("traceparent")
        if isinstance(raw_tp, str) and raw_tp:
            tp = raw_tp
        elif is_valid_trace_id(ev.trace_id) and is_valid_span_id(ev.span_id):
            tp = format_traceparent(ev.trace_id, ev.span_id)
        else:
            tp = f"00-{ev.trace_id}-{ev.span_id}-01"

        typer.echo(
            f"  * {ev.event_id[:10]} [{ev.status.value}] {ev.layer.value}/{ev.engine_name}/"
            f"{ev.test_case} span={ev.span_id} duration={ev.duration_ms}ms "
            f"evidence={len(ev.evidence)}"
        )
        typer.echo(f"      traceparent={tp}")
        for ref in ev.evidence:
            digest = f" sha256={ref.sha256[:12]}" if ref.sha256 else ""
            typer.echo(f"      evidence[{ref.kind.value}]: {ref.path}{digest}")
        if ev.error:
            fp = f" fingerprint={ev.error_fingerprint}" if ev.error_fingerprint else ""
            typer.echo(f"      error={ev.error.error_type}: {ev.error.message}{fp}")


@runs_app.command("report")
def report_run_cmd(
    run_id: Annotated[str, typer.Argument(help="Run ID to generate a report for.")],
    report_format: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Report format: text, markdown, json, html, pdf, junit, or sarif.",
        ),
    ] = "text",
    junit_warn_as: Annotated[
        Literal["failure", "skipped"] | None,
        typer.Option(
            "--junit-warn-as",
            help="Map QAMesh warn events to JUnit failure or skipped when warnings exist.",
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Optional path to write the rendered report."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Shortcut for --format json."),
    ] = False,
) -> None:
    """Generate a deterministic report with layer summaries, failure clusters, and trace spans."""
    store: SQLiteStore | None = None
    rendered: str | bytes = ""
    try:
        fmt = "json" if json_output else report_format.lower()
        if fmt not in _REPORT_FORMATS:
            allowed = ", ".join(sorted(_REPORT_FORMATS))
            raise ValueError(f"Unsupported report format '{fmt}'. Choose from: {allowed}")
        if fmt == "pdf" and output is None:
            raise ValueError("PDF reports require --output path.pdf.")
        cfg = load_config(config_path=config)
        inventory = (
            load_requirement_inventory(cfg.requirements_inventory)
            if cfg.requirements_inventory is not None
            else None
        )
        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        store.recover_stale_runs()
        run_record = store.get_run(run_id)
        if run_record is None:
            typer.echo(f"Run '{run_id}' not found.", err=True)
            raise typer.Exit(code=2)
        events = load_run_events(store, run_record)
        release_policy = ReleaseGatePolicy.model_validate(cfg.release_policy)
        run_report = build_run_report(
            run_record,
            events,
            release_policy=release_policy,
            requirements_inventory=inventory,
        )
        root_dir = config.resolve().parent if config is not None else Path.cwd()
        rendered = (
            render_html_pdf(
                _render_report(
                    report_format="html",
                    run_report=run_report,
                    events=events,
                    cfg=cfg,
                    store=store,
                    root_dir=root_dir,
                    requirements_inventory=inventory,
                )
            )
            if fmt == "pdf"
            else _render_report(
                report_format=fmt,
                run_report=run_report,
                events=events,
                cfg=cfg,
                store=store,
                root_dir=root_dir,
                junit_warn_as=junit_warn_as,
                requirements_inventory=inventory,
            )
        )
    except (ConfigError, StorageError, ValueError, RuntimeError) as exc:
        typer.echo(f"Failed to generate report for '{run_id}': {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(rendered, bytes):
            output.write_bytes(rendered)
            typer.echo(f"Searchable PDF report written to {output}")
            return
        output.write_text(rendered, encoding="utf-8")
        if not json_output:
            typer.echo(f"Report written to {output}")
            return
    typer.echo(rendered)


@runs_app.command("trace")
def trace_runs_cmd(
    trace_id: Annotated[str, typer.Argument(help="32-character W3C trace ID to inspect.")],
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit cross-layer trace report as JSON."),
    ] = False,
) -> None:
    """Correlate runs and events across layers sharing a W3C trace_id."""
    store: SQLiteStore | None = None
    try:
        if not is_valid_trace_id(trace_id):
            raise ValueError(
                f"Invalid W3C trace_id '{trace_id}': expected 32 lowercase non-zero hex chars"
            )
        cfg = load_config(config_path=config)
        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        store.recover_stale_runs()
        runs = store.list_runs_by_trace(trace_id)
        events = store.list_events_by_trace(trace_id)
        if not runs and not events:
            typer.echo(f"No runs or events found for trace '{trace_id}'.", err=True)
            raise typer.Exit(code=2)
    except (ConfigError, StorageError, ValueError) as exc:
        typer.echo(f"Failed to trace '{trace_id}': {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    report = build_trace_report(trace_id, runs, events)
    if json_output:
        _print_json(report.model_dump(mode="json"))
    else:
        typer.echo(format_trace_report_text(report))


@runs_app.command("flakes")
def runs_flakes_cmd(
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", min=1, max=500, help="Recent runs to analyze."),
    ] = 30,
    engine: Annotated[
        str | None,
        typer.Option("--engine", "-e", help="Filter flakiness report by engine."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit flakiness report as JSON."),
    ] = False,
) -> None:
    """Analyze chronological pass/fail transitions to detect flaky tests."""
    store: SQLiteStore | None = None
    try:
        _, _, store = _load_runtime(config)
        store.initialize()
        store.recover_stale_runs()
        report = analyze_flakiness(store, limit=limit, engine=engine)
    except (ConfigError, StorageError) as exc:
        typer.echo(f"Failed to analyze flakiness: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json(report.model_dump(mode="json"))
        return

    typer.echo(
        f"Stability Summary (runs={report.runs_analyzed}, flaky={report.flaky_tests}, "
        f"regressed={report.regressed_tests}, fixed={report.fixed_tests}, "
        f"failing={report.consistently_failing_tests}, "
        f"insufficient_history={report.insufficient_history_tests})"
    )
    for ins in report.insights:
        typer.echo(
            f"  [{ins.classification}] {ins.test_key} "
            f"(rate={ins.flake_rate:.2f}, flips={ins.transitions}, "
            f"pass={ins.passed_count}/total={ins.total_executions}, "
            f"revision={'known' if ins.provenance_available else 'unknown'})"
        )


@plan_app.command("risk")
def plan_risk_cmd(
    changed: Annotated[
        list[str] | None,
        typer.Option("--changed", help="Changed file paths to weight risk scoring."),
    ] = None,
    max_tests: Annotated[
        int | None,
        typer.Option("--max-tests", min=1, help="Limit number of prioritized tests."),
    ] = None,
    min_score: Annotated[
        float,
        typer.Option(
            "--min-score",
            min=0.0,
            max=100.0,
            help="Minimum uncalibrated ranking score (not a probability).",
        ),
    ] = 0.0,
    impact_map_path: Annotated[
        Path | None,
        typer.Option(
            "--impact-map",
            help="Optional local JSON/YAML changed-path to stable test-ID mapping.",
        ),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit risk selection plan as JSON."),
    ] = False,
) -> None:
    """Rank and select tests by changed-file proximity, recent failures, and flakiness."""
    store: SQLiteStore | None = None
    try:
        cfg, registry, store = _load_runtime(config)
        store.initialize()
        store.recover_stale_runs()
        root_dir = config.resolve().parent if config is not None else Path.cwd()
        impact_map = load_test_impact_map(impact_map_path) if impact_map_path else None
        plan = select_risk_based_tests(
            config=cfg,
            registry=registry,
            store=store,
            root_dir=root_dir,
            changed_files=changed or [],
            max_tests=max_tests,
            min_risk_score=min_score,
            impact_map=impact_map,
        )
    except (ConfigError, PluginRegistryError, StorageError, ValueError) as exc:
        typer.echo(f"Failed to compute risk plan: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json(plan.model_dump(mode="json"))
        return

    typer.echo(
        f"Risk Selection Plan for {plan.project_name} "
        f"({plan.selected_count}/{plan.total_candidates} selected; mode={plan.selection_mode})"
    )
    for item in plan.selected[:20]:
        typer.echo(
            f"  [{item.priority.upper():8s} rank={item.risk_score:5.1f}] "
            f"{item.test_key} — {', '.join(item.reasons) or 'baseline'}"
        )


@plugin_app.command("scaffold")
def plugin_scaffold_cmd(
    name: Annotated[str, typer.Argument(help="Plugin slug (lowercase, e.g. 'my_engine').")],
    kind: Annotated[
        str,
        typer.Option("--kind", "-k", help="Plugin type: engine, notifier, or both."),
    ] = "engine",
    layer: Annotated[
        str,
        typer.Option("--layer", help="Default LayerType for engine plugins."),
    ] = "api",
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="Parent directory for generated plugin package."),
    ] = Path("."),
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit scaffolded file list as JSON."),
    ] = False,
) -> None:
    """Scaffold an external QAMesh engine or notifier plugin package using qamesh.sdk."""
    from qamesh.sdk import scaffold_plugin_project

    cleaned_kind = kind.lower()
    if cleaned_kind not in {"engine", "notifier", "both"}:
        typer.echo("Invalid --kind. Choose from: engine, notifier, both.", err=True)
        raise typer.Exit(code=2)
    typed_kind: Literal["engine", "notifier", "both"] = (
        "engine"
        if cleaned_kind == "engine"
        else ("notifier" if cleaned_kind == "notifier" else "both")
    )
    try:
        res = scaffold_plugin_project(
            name,
            output_dir=out,
            kind=typed_kind,
            layer=layer,
        )
    except ValueError as exc:
        typer.echo(f"Plugin scaffold error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    if json_output:
        _print_json(res)
    else:
        typer.echo(f"Scaffolded plugin '{res['distribution']}' in {res['project_root']}")
        for fpath in res["files"]:
            typer.echo(f"  + {fpath}")


@mcp_app.command("serve")
def mcp_serve_cmd(
    transport: Annotated[
        str,
        typer.Option("--transport", "-t", help="MCP transport: stdio or streamable-http."),
    ] = "stdio",
    host: Annotated[
        str | None,
        typer.Option("--host", help="Bind host for streamable-http transport."),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", min=1, max=65535, help="Port for streamable-http transport."),
    ] = None,
    profile: Annotated[
        str | None,
        typer.Option(
            "--profile",
            help="Permission profile override: read_only, execute, or author.",
        ),
    ] = None,
    root: Annotated[
        Path | None,
        typer.Option("--root", help="Workspace root directory for static discovery."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    auth_token: Annotated[
        str | None,
        typer.Option(
            "--auth-token",
            envvar="QAMESH_SERVER_TOKEN",
            help="Bearer token protecting remote streamable-http access.",
        ),
    ] = None,
    allow_insecure_remote: Annotated[
        bool,
        typer.Option(
            "--allow-insecure-remote",
            help="Allow non-loopback binding without a bearer token (unsafe).",
        ),
    ] = False,
    allowed_origin: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-origin",
            help="Additional allowed HTTP Origin header (repeatable).",
        ),
    ] = None,
    allowed_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-host",
            help="Additional allowed HTTP Host header (repeatable).",
        ),
    ] = None,
    debug: Annotated[
        bool,
        typer.Option("--debug", help="Enable verbose MCP server logging on stderr."),
    ] = False,
) -> None:
    """Start the QAMesh MCP Server over stdio or streamable-http."""
    try:
        resolved_transport = transport.lower()
        if resolved_transport not in {"stdio", "streamable-http"}:
            raise ValueError(
                f"Unsupported MCP transport '{transport}'. Choose 'stdio' or 'streamable-http'."
            )

        cfg = load_config(config_path=config)
        configure_logging(
            level="DEBUG" if debug else cfg.logging.level,
            json_format=cfg.logging.json_format,
        )
        resolved_profile = PermissionProfile(profile) if profile is not None else None
        resolved_host = host or cfg.mcp.host
        resolved_port = port if port is not None else cfg.mcp.port

        from qamesh.mcp.server import run_mcp_server

        if resolved_transport == "streamable-http":
            typer.echo(
                f"Starting QAMesh MCP server (streamable-http) at "
                f"http://{resolved_host}:{resolved_port}/mcp",
                err=True,
            )
            run_mcp_server(
                transport="streamable-http",
                host=resolved_host,
                port=resolved_port,
                config_path=config,
                root_dir=root,
                permission_profile=resolved_profile,
                auth_token=auth_token,
                allow_insecure_remote=allow_insecure_remote,
                allowed_origins=tuple(allowed_origin or ()),
                allowed_hosts=tuple(allowed_host or ()),
                debug=debug,
            )
        else:
            run_mcp_server(
                transport="stdio",
                config_path=config,
                root_dir=root,
                permission_profile=resolved_profile,
                debug=debug,
            )
    except (ConfigError, RuntimeError, ValueError) as exc:
        typer.echo(f"Failed to start QAMesh MCP server: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc


@report_app.command("serve")
def report_serve_cmd(
    host: Annotated[
        str,
        typer.Option("--host", help="Bind address for the dashboard HTTP server."),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option("--port", min=0, max=65535, help="Port for the dashboard HTTP server."),
    ] = 8780,
    assets_dir: Annotated[
        Path | None,
        typer.Option("--assets-dir", help="Optional path to compiled dashboard/dist assets."),
    ] = None,
    open_browser: Annotated[
        bool,
        typer.Option("--open/--no-open", help="Open the dashboard URL in the default browser."),
    ] = False,
    auth_token: Annotated[
        str | None,
        typer.Option(
            "--auth-token",
            envvar="QAMESH_SERVER_TOKEN",
            help="Bearer token protecting remote dashboard HTTP access.",
        ),
    ] = None,
    allow_insecure_remote: Annotated[
        bool,
        typer.Option(
            "--allow-insecure-remote",
            help="Allow non-loopback binding without a bearer token (unsafe).",
        ),
    ] = False,
    allowed_origin: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-origin",
            help="Additional allowed HTTP Origin header (repeatable).",
        ),
    ] = None,
    allowed_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-host",
            help="Additional allowed HTTP Host header (repeatable).",
        ),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
) -> None:
    """Serve the interactive QAMesh dashboard and telemetry REST API."""
    from qamesh.dashboard import create_dashboard_server

    server = None
    try:
        cfg = load_config(config_path=config)
        configure_logging(level=cfg.logging.level, json_format=cfg.logging.json_format)
        root_dir = config.resolve().parent if config is not None else Path.cwd()
        server = create_dashboard_server(
            cfg,
            host=host,
            port=port,
            assets_dir=assets_dir,
            root_dir=root_dir,
            auth_token=auth_token,
            allow_insecure_remote=allow_insecure_remote,
            allowed_origins=tuple(allowed_origin or ()),
            allowed_hosts=tuple(allowed_host or ()),
        )
        typer.echo(f"QAMesh Dashboard serving at {server.url}")
        if server.assets_dir is not None:
            typer.echo(f"  Assets: {server.assets_dir}")
        else:
            typer.echo("  Assets: API-only fallback (run `pnpm --dir dashboard build` for full UI)")
        if open_browser:
            webbrowser.open(server.url)
        server.serve_forever()
    except KeyboardInterrupt:
        typer.echo("\nShutting down QAMesh dashboard server.")
    except (ConfigError, PluginRegistryError, StorageError, ValueError, OSError) as exc:
        typer.echo(f"Failed to start dashboard server: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if server is not None:
            server.close()


@report_app.command("export")
def report_export_cmd(
    out: Annotated[
        Path,
        typer.Option("--out", "-o", help="Destination directory for static report bundle."),
    ] = Path(".qamesh/report-bundle"),
    limit: Annotated[
        int,
        typer.Option("--limit", "-n", min=1, max=500, help="Maximum recent runs to export."),
    ] = 50,
    run_id: Annotated[
        str | None,
        typer.Option("--run-id", help="Export only a specific run ID and its trace."),
    ] = None,
    assets_dir: Annotated[
        Path | None,
        typer.Option("--assets-dir", help="Optional path to compiled dashboard/dist assets."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    single_file: Annotated[
        bool,
        typer.Option(
            "--single-file",
            help="Write a single self-contained HTML report file runnable directly over file://.",
        ),
    ] = False,
    event_limit: Annotated[
        int | None,
        typer.Option(
            "--event-limit",
            min=1,
            max=10_000,
            help=(
                "Bound embedded event details per run in single-file reports. Run summaries "
                "remain complete. Omit for full offline detail."
            ),
        ),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit export summary as JSON."),
    ] = False,
) -> None:
    """Export a self-contained static HTML + JSON + evidence dashboard bundle."""
    from qamesh.dashboard import export_static_bundle

    store: SQLiteStore | None = None
    try:
        cfg, registry, store = _load_runtime(config)
        store.initialize()
        store.recover_stale_runs()
        root_dir = config.resolve().parent if config is not None else Path.cwd()
        if event_limit is not None and not single_file:
            raise ValueError("--event-limit requires --single-file")
        if single_file:
            target_file = (
                out if out.suffix.lower() in {".html", ".htm"} else (out / "report.html")
            ).resolve()
            html_content = build_standalone_html_from_store(
                store,
                project_name=cfg.project_name,
                environment=cfg.environment,
                config_redacted=redact_secrets(cfg.model_dump(mode="json")),
                limit=limit,
                run_id=run_id,
                artifacts_dir=cfg.execution.artifacts_dir,
                root_dir=root_dir,
                requirements_inventory=(
                    load_requirement_inventory(cfg.requirements_inventory)
                    if cfg.requirements_inventory is not None
                    else None
                ),
                event_limit=event_limit,
            )
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(html_content, encoding="utf-8")
            runs_count = len(store.list_runs(limit=limit)) if run_id is None else 1
            summary: dict[str, Any] = {
                "single_file": True,
                "output_file": str(target_file),
                "runs_exported": runs_count,
                "size_bytes": len(html_content.encode("utf-8")),
                "event_detail_scope": "bounded" if event_limit is not None else "full",
                "event_limit_per_run": event_limit,
            }
        else:
            summary = export_static_bundle(
                cfg,
                store,
                registry,
                output_dir=out,
                assets_dir=assets_dir,
                limit=limit,
                run_id=run_id,
                root_dir=root_dir,
            )
    except (ConfigError, PluginRegistryError, StorageError, ValueError) as exc:
        typer.echo(f"Failed to export static report bundle: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json(summary)
    elif summary.get("single_file"):
        typer.echo(f"Exported standalone HTML report to {summary['output_file']}")
    else:
        typer.echo(f"Exported static report bundle to {summary['output_dir']}")
        typer.echo(
            f"  runs={summary['runs_exported']} traces={summary['traces_exported']} "
            f"artifacts={summary['artifacts_copied']} ui_bundled={summary['assets_bundled']}"
        )
        if summary.get("standalone_report_file"):
            typer.echo(f"  standalone_html={summary['standalone_report_file']}")


@explore_app.command("approve")
def explore_approve_command(
    proposal_file: Annotated[
        Path,
        typer.Argument(
            help=(
                "Path to healing-proposals.json, replay-report.json, "
                "or single HealingProposal JSON."
            )
        ),
    ],
    proposal_id: Annotated[
        str | None,
        typer.Option("--proposal-id", help="Specific proposal ID if multiple proposals exist."),
    ] = None,
    target_file: Annotated[
        Path | None,
        typer.Option("--target-file", help="Workspace file to patch when --apply is specified."),
    ] = None,
    apply_patch: Annotated[
        bool,
        typer.Option("--apply", help="Apply proposed selector replacement to target file."),
    ] = False,
    reject: Annotated[
        bool,
        typer.Option("--reject", help="Reject the healing proposal instead of approving it."),
    ] = False,
    approved: Annotated[
        bool,
        typer.Option("--approved/--no-approved", help="Require explicit approval confirmation."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Deprecated flag; requires interactive confirmation or --approval-token.",
        ),
    ] = False,
    approval_token: Annotated[
        str | None,
        typer.Option(
            "--approval-token",
            envvar=APPROVAL_TOKEN_ENV_VAR,
            help="Out-of-band approval token matching QAMESH_APPROVAL_TOKEN or mcp.approval_token.",
        ),
    ] = None,
    approver: Annotated[
        str | None,
        typer.Option("--approver", help="Explicit operator identity recording the decision."),
    ] = None,
    root: Annotated[
        Path | None,
        typer.Option("--root", help="Workspace root directory bounding target_file edits."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Optional path to qamesh.yaml."),
    ] = None,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Output approval result as JSON."),
    ] = False,
) -> None:
    """Explicitly approve, reject, or apply a non-silent HealingProposal."""
    from qamesh.engines.explore import apply_or_update_healing_proposal

    workspace_root = (root or Path.cwd()).resolve()
    allowed_roots: list[Path] = [workspace_root]
    configured_secret: str | None = None
    try:
        cfg_file = config.resolve() if config is not None else find_config_file(cwd=workspace_root)
        cfg = load_config(config_path=cfg_file, cwd=workspace_root)
        configured_secret = cfg.mcp.approval_token
        art_dir = (
            cfg.execution.artifacts_dir
            if cfg.execution.artifacts_dir.is_absolute()
            else (workspace_root / cfg.execution.artifacts_dir)
        )
        allowed_roots.append(art_dir.resolve())
    except ConfigError:
        allowed_roots.append((workspace_root / ".qamesh" / "artifacts").resolve())

    resolved_proposal = (
        proposal_file if proposal_file.is_absolute() else (workspace_root / proposal_file)
    ).resolve()
    if not any(
        resolved_proposal == base or base in resolved_proposal.parents for base in allowed_roots
    ):
        typer.echo(
            f"Healing proposal action failed: proposal_file outside allowed workspace/artifacts: "
            f"{redact_text(str(proposal_file))}",
            err=True,
        )
        raise typer.Exit(code=2)

    decision: Literal["approved", "rejected"] = "rejected" if reject else "approved"
    _ = (approved, yes)
    interactive_confirmed = False
    if decision == "approved" and not approval_token:
        try:
            prompt_action = (
                "Apply approved healing patch" if apply_patch else "Approve healing proposal"
            )
            target_label = f" onto '{target_file}'" if apply_patch and target_file else ""
            if not typer.confirm(
                f"{prompt_action}{target_label}?",
                default=False,
                err=json_output,
            ):
                typer.echo(
                    "Healing proposal action cancelled: human confirmation required.", err=True
                )
                raise typer.Exit(code=2)
            interactive_confirmed = True
        except typer.Abort as exc:
            typer.echo(
                "Healing proposal action failed: interactive confirmation or "
                "--approval-token is required.",
                err=True,
            )
            raise typer.Exit(code=2) from exc

    try:
        result = apply_or_update_healing_proposal(
            proposal_file=resolved_proposal,
            root_dir=workspace_root,
            decision=decision,
            proposal_id=proposal_id,
            target_file=target_file,
            apply_patch=apply_patch,
            approval_token=approval_token,
            configured_approval_secret=configured_secret,
            interactive_confirmed=interactive_confirmed,
            channel="cli",
            actor=approver,
        )
    except (PermissionDeniedError, ExecutionPolicyError, ValueError, json.JSONDecodeError) as exc:
        typer.echo(f"Healing proposal action failed: {redact_text(str(exc))}", err=True)
        raise typer.Exit(code=2) from exc

    if json_output:
        _print_json(result)
        return

    identity_tag = str(
        result.get("approved_identity_assurance")
        or (
            "independently-authenticated"
            if result.get("approved_identity_verified")
            else result.get("approved_identity_source") or "unverified-claim/token"
        )
    )
    typer.echo(
        f"Healing proposal {result['proposal_id']} -> {result['status']} "
        f"by {result.get('approved_by')} [{identity_tag}] "
        f"(original_failure_preserved={result['original_failure_preserved']})"
    )
    if result.get("applied_target_file"):
        typer.echo(f"  patched: {result['applied_target_file']}")
    if result.get("original_backup_path"):
        typer.echo(f"  backup: {result['original_backup_path']}")
    if result.get("patch_diff"):
        typer.echo(result["patch_diff"])


def main() -> None:
    """Console script entry point."""
    sys.exit(app(standalone_mode=True))


if __name__ == "__main__":
    main()
