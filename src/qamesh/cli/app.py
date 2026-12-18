"""Command-line interface for QAMesh deterministic execution and run inspection."""

from __future__ import annotations

import importlib.util
import json
import platform
import shutil
import sys
import webbrowser
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
import yaml

from qamesh import __version__
from qamesh.core.config import (
    ConfigError,
    PermissionProfile,
    QAMeshConfig,
    find_config_file,
    load_config,
    redact_secrets,
    redact_text,
)
from qamesh.core.events import (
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
from qamesh.core.logging import configure_logging
from qamesh.core.plugins import PluginRegistry, PluginRegistryError, build_default_registry
from qamesh.core.reporting import (
    analyze_flakiness,
    build_run_report,
    build_standalone_html_from_store,
    build_trace_report,
    format_run_report_html,
    format_run_report_markdown,
    format_run_report_text,
    format_trace_report_text,
    select_risk_based_tests,
)
from qamesh.core.storage import SQLiteStore, StorageError

app = typer.Typer(
    name="qamesh",
    help="QAMesh: AI-first hybrid quality engineering platform.",
    no_args_is_help=True,
    add_completion=False,
)
engines_app = typer.Typer(help="Discover and inspect registered QAMesh engine adapters.")
notifiers_app = typer.Typer(help="Discover and inspect registered QAMesh notification plugins.")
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
explore_app = typer.Typer(
    help="Review, approve, or apply exploration self-healing proposals.",
    no_args_is_help=True,
)
app.add_typer(engines_app, name="engines")
app.add_typer(notifiers_app, name="notifiers")
app.add_typer(runs_app, name="runs")
app.add_typer(plan_app, name="plan")
app.add_typer(plugin_app, name="plugin")
app.add_typer(mcp_app, name="mcp")
app.add_typer(report_app, name="report")
app.add_typer(explore_app, name="explore")

_REPORT_FORMATS: frozenset[str] = frozenset({"text", "markdown", "json", "html"})


def _print_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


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
) -> str:
    fmt = report_format.lower()
    if fmt not in _REPORT_FORMATS:
        allowed = ", ".join(sorted(_REPORT_FORMATS))
        raise ValueError(f"Unsupported report format '{report_format}'. Choose from: {allowed}")
    if fmt == "json":
        return json.dumps(run_report.model_dump(mode="json"), indent=2, default=str)
    if fmt == "markdown":
        return format_run_report_markdown(run_report)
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
    except (ConfigError, PluginRegistryError, StorageError) as exc:
        healthy = False
        checks["error"] = redact_text(str(exc))
    finally:
        if store is not None:
            store.close()

    checks["status"] = "ok" if healthy else "error"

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
            providers = (
                ", ".join(
                    f"{p['name']}({'enabled' if p['enabled'] else 'disabled'})"
                    for p in checks.get("registered_providers", [])
                )
                or "(none)"
            )
            typer.echo(f"  providers: {providers}")
        else:
            typer.echo(f"  error:   {checks['error']}", err=True)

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
            help="Report format when saving --report-out (text|markdown|json|html).",
        ),
    ] = "text",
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
        run_report = build_run_report(run_record, events)
        if report_out is not None:
            root_dir = config.resolve().parent if config is not None else Path.cwd()
            rendered_report = _render_report(
                report_format=report_format,
                run_report=run_report,
                events=events,
                cfg=cfg,
                store=store,
                root_dir=root_dir,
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
        events = store.list_events(run_id)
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
        typer.Option("--format", "-f", help="Report format: text, markdown, json, or html."),
    ] = "text",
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
    rendered: str = ""
    try:
        fmt = "json" if json_output else report_format.lower()
        if fmt not in _REPORT_FORMATS:
            allowed = ", ".join(sorted(_REPORT_FORMATS))
            raise ValueError(f"Unsupported report format '{fmt}'. Choose from: {allowed}")
        cfg = load_config(config_path=config)
        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        store.recover_stale_runs()
        run_record = store.get_run(run_id)
        if run_record is None:
            typer.echo(f"Run '{run_id}' not found.", err=True)
            raise typer.Exit(code=2)
        events = store.list_events(run_id)
        run_report = build_run_report(run_record, events)
        root_dir = config.resolve().parent if config is not None else Path.cwd()
        rendered = _render_report(
            report_format=fmt,
            run_report=run_report,
            events=events,
            cfg=cfg,
            store=store,
            root_dir=root_dir,
        )
    except (ConfigError, StorageError, ValueError) as exc:
        typer.echo(f"Failed to generate report for '{run_id}': {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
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
        f"Flakiness Summary (runs={report.runs_analyzed}, flaky={report.flaky_tests}, "
        f"failing={report.consistently_failing_tests}, stable={report.stable_tests})"
    )
    for ins in report.insights:
        typer.echo(
            f"  [{ins.classification}] {ins.test_key} "
            f"(rate={ins.flake_rate:.2f}, flips={ins.transitions}, "
            f"pass={ins.passed_count}/total={ins.total_executions})"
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
        typer.Option("--min-score", min=0.0, max=100.0, help="Minimum risk score threshold."),
    ] = 0.0,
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
        plan = select_risk_based_tests(
            config=cfg,
            registry=registry,
            store=store,
            root_dir=root_dir,
            changed_files=changed or [],
            max_tests=max_tests,
            min_risk_score=min_score,
        )
    except (ConfigError, PluginRegistryError, StorageError) as exc:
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
        f"({plan.selected_count}/{plan.total_candidates} selected)"
    )
    for item in plan.selected[:20]:
        typer.echo(
            f"  [{item.priority.upper():8s} {item.risk_score:5.1f}] "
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
            )
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(html_content, encoding="utf-8")
            runs_count = len(store.list_runs(limit=limit)) if run_id is None else 1
            summary: dict[str, Any] = {
                "single_file": True,
                "output_file": str(target_file),
                "runs_exported": runs_count,
                "size_bytes": len(html_content.encode("utf-8")),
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
