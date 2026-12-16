"""Command-line interface for QAMesh deterministic execution and run inspection."""

from __future__ import annotations

import json
import platform
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from qamesh import __version__
from qamesh.core.config import (
    ConfigError,
    QAMeshConfig,
    find_config_file,
    load_config,
    redact_secrets,
)
from qamesh.core.events import RunStatus
from qamesh.core.execution import ExecutionRunner, ExecutionRunnerError
from qamesh.core.logging import configure_logging
from qamesh.core.plugins import PluginRegistry, PluginRegistryError, build_default_registry
from qamesh.core.storage import SQLiteStore, StorageError

app = typer.Typer(
    name="qamesh",
    help="QAMesh: AI-first hybrid quality engineering platform.",
    no_args_is_help=True,
    add_completion=False,
)
engines_app = typer.Typer(help="Discover and inspect registered QAMesh engine adapters.")
runs_app = typer.Typer(help="Inspect persisted test runs and execution events.")
app.add_typer(engines_app, name="engines")
app.add_typer(runs_app, name="runs")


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
    checks: dict[str, Any] = {
        "qamesh_version": __version__,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "config_file": str(find_config_file()) if config is None else str(config),
    }

    healthy = True
    try:
        cfg, registry, store = _load_runtime(config)
        store.initialize()
        store.close()
        checks["config_valid"] = True
        checks["storage_ready"] = True
        checks["sqlite_path"] = str(cfg.storage.sqlite_path)
        checks["registered_engines"] = [meta.name for meta in registry.list_engines()]
    except (ConfigError, PluginRegistryError, StorageError) as exc:
        healthy = False
        checks["error"] = str(exc)

    checks["status"] = "ok" if healthy else "error"

    if json_output:
        _print_json(checks)
    else:
        typer.echo(f"QAMesh Doctor ({checks['status'].upper()})")
        typer.echo(f"  qamesh:  {checks['qamesh_version']}")
        typer.echo(f"  python:  {checks['python_version']}")
        typer.echo(f"  config:  {checks['config_file']}")
        if healthy:
            typer.echo(f"  sqlite:  {checks['sqlite_path']}")
            engines = ", ".join(checks["registered_engines"]) or "(none)"
            typer.echo(f"  engines: {engines}")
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
        typer.Option("--scenario", help="Scenario override passed to dummy/supported engines."),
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
    try:
        cfg, registry, store = _load_runtime(config)
        runner = ExecutionRunner(config=cfg, registry=registry, store=store)
        overrides: dict[str, dict[str, object]] | None = None
        if scenario is not None:
            overrides = {"dummy": {"scenario": scenario}}

        run_record, events = runner.run(
            engines=engine,
            suite_name=suite,
            test_filters=tuple(filter_expr or ()),
            engine_options_override=overrides,
        )
    except (
        ConfigError,
        PluginRegistryError,
        ExecutionRunnerError,
        StorageError,
        ValueError,
    ) as exc:
        if json_output:
            _print_json({"error": str(exc)})
        else:
            typer.echo(f"Execution failed: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json(
            {
                "run": run_record.model_dump(mode="json"),
                "events": [ev.model_dump(mode="json") for ev in events],
            }
        )
    else:
        typer.echo(
            f"Run {run_record.run_id} [{run_record.status.value.upper()}] "
            f"trace={run_record.trace_id} "
            f"(total={run_record.total_events}, passed={run_record.passed_events}, "
            f"failed={run_record.failed_events}, skipped={run_record.skipped_events}, "
            f"error={run_record.error_events}, duration={run_record.duration_ms}ms)"
        )
        for ev in events:
            typer.echo(
                f"  - [{ev.status.value}] {ev.engine_name}/{ev.suite_name}::{ev.test_case} "
                f"({ev.duration_ms}ms)"
            )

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
            f"{r.run_id}  {r.status.value:<8}  engines={engines}  "
            f"total={r.total_events} passed={r.passed_events} failed={r.failed_events} "
            f"started={r.started_at.isoformat()}"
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
        run_record = store.get_run(run_id)
        if run_record is None:
            typer.echo(f"Run '{run_id}' not found.", err=True)
            raise typer.Exit(code=2)
        events = store.list_events(run_id)
    except (ConfigError, StorageError) as exc:
        typer.echo(f"Failed to load run '{run_id}': {exc}", err=True)
        raise typer.Exit(code=2) from exc
    finally:
        if store is not None:
            store.close()

    if json_output:
        _print_json(
            {
                "run": run_record.model_dump(mode="json"),
                "events": [ev.model_dump(mode="json") for ev in events],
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
    for ev in events:
        typer.echo(
            f"  * {ev.event_id[:10]} [{ev.status.value}] {ev.engine_name}/{ev.test_case} "
            f"span={ev.span_id} duration={ev.duration_ms}ms evidence={len(ev.evidence)}"
        )
        if ev.error:
            typer.echo(f"      error={ev.error.error_type}: {ev.error.message}")


def main() -> None:
    """Console script entry point."""
    sys.exit(app(standalone_mode=True))


if __name__ == "__main__":
    main()
