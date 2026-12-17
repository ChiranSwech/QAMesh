"""Deterministic static project discovery, route extraction, and test planning."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import Field

from qamesh.core.config.loader import find_config_file, redact_secrets
from qamesh.core.config.models import QAMeshConfig
from qamesh.core.events.schema_v1 import LayerType, RunRecord, StrictSchemaModel
from qamesh.core.plugins.registry import PluginRegistry
from qamesh.core.storage.base import RunStore

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        ".clean-venv",
        ".qamesh",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "__pycache__",
        "dist",
        "build",
    }
)
_TS_CONFIG_NAMES: frozenset[str] = frozenset(
    {
        "playwright.config.ts",
        "playwright.config.js",
        "playwright.config.mts",
        "playwright.config.mjs",
        "playwright.config.cts",
        "playwright.config.cjs",
    }
)
_TS_TEST_RE = re.compile(r"""(?:test|it)(?:\.(?:only|skip))?\(\s*(['"`])(.+?)\1""")
_TS_GOTO_RE = re.compile(r"""\.goto\(\s*(['"`])(.+?)\1""")
_TS_FETCH_RE = re.compile(r"""\bfetch\(\s*(['"`])(.+?)\1""")
_HTTP_METHODS: frozenset[str] = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "options"}
)


class DiscoveredTestFile(StrictSchemaModel):
    """Static summary of a discovered test file in the workspace."""

    path: str
    framework: Literal["pytest", "playwright_ts", "qamesh_yaml"]
    layer: LayerType
    tests: list[str] = Field(default_factory=list[str])
    routes: list[str] = Field(default_factory=list[str])


class DiscoveredRoute(StrictSchemaModel):
    """Static route/endpoint discovered from configuration or test files."""

    route: str
    method: str | None = None
    layer: LayerType
    source: str
    test_case: str | None = None


class ProjectInspection(StrictSchemaModel):
    """Redacted static project overview returned by inspect_project."""

    root_dir: str
    config_file: str | None = None
    project_name: str
    environment: str
    config: dict[str, Any] = Field(default_factory=dict[str, Any])
    registered_engines: list[dict[str, Any]] = Field(default_factory=list[dict[str, Any]])
    configured_engines: list[str] = Field(default_factory=list[str])
    playwright_configs: list[str] = Field(default_factory=list[str])
    test_files: list[DiscoveredTestFile] = Field(default_factory=list[DiscoveredTestFile])
    latest_run: RunRecord | None = None


class RouteDiscoveryResult(StrictSchemaModel):
    """Result of deterministic static route/endpoint discovery."""

    root_dir: str
    sources_scanned: int = Field(ge=0)
    total_routes: int = Field(ge=0)
    routes: list[DiscoveredRoute] = Field(default_factory=list[DiscoveredRoute])


class PlannedStep(StrictSchemaModel):
    """Single engine execution step inside a deterministic TestPlan."""

    engine: str
    layer: LayerType
    suite_name: str
    test_filters: list[str] = Field(default_factory=list[str])
    options_override: dict[str, Any] = Field(default_factory=dict[str, Any])
    cli_command: str
    rationale: str


class TestPlan(StrictSchemaModel):
    """Structured deterministic test plan generated without LLM guesswork."""

    project_name: str
    environment: str
    scope: str
    steps: list[PlannedStep] = Field(default_factory=list[PlannedStep])
    matched_routes: list[str] = Field(default_factory=list[str])
    matched_tests: list[str] = Field(default_factory=list[str])
    warnings: list[str] = Field(default_factory=list[str])


def _iter_workspace_files(root_dir: Path) -> list[Path]:
    collected: list[Path] = []
    if not root_dir.is_dir():
        return collected
    for current, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fname in sorted(filenames):
            collected.append(Path(current) / fname)
    return collected


def _is_python_test_file(path: Path) -> bool:
    name = path.name
    return path.suffix == ".py" and (name.startswith("test_") or name.endswith("_test.py"))


def _is_ts_test_file(path: Path) -> bool:
    name = path.name.lower()
    return any(
        name.endswith(suffix)
        for suffix in (
            ".spec.ts",
            ".spec.js",
            ".spec.mts",
            ".spec.mjs",
            ".test.ts",
            ".test.js",
            ".test.mts",
            ".test.mjs",
        )
    )


def _infer_python_layer(rel_path: str, source: str) -> LayerType:
    lower_path = rel_path.lower()
    lower_src = source.lower()
    if "deepeval" in lower_src or "ragas" in lower_src or "/evals/" in f"/{lower_path}":
        return LayerType.AI_EVAL
    if "k6" in lower_src or "/perf/" in f"/{lower_path}":
        return LayerType.PERFORMANCE
    if "explorationtrace" in lower_src or "/explore/" in f"/{lower_path}":
        return LayerType.EXPLORATORY
    if (
        "qamesh_audit_accessibility" in lower_src
        or "axe_playwright" in lower_src
        or "/accessibility/" in f"/{lower_path}"
        or "/a11y/" in f"/{lower_path}"
    ):
        return LayerType.ACCESSIBILITY
    if "mobilewright" in lower_src or "mobilecli" in lower_src or "/mobile/" in f"/{lower_path}":
        return LayerType.MOBILE
    if (
        "playwright" in lower_src
        or "qamesh_page" in lower_src
        or "qamesh_browser_context" in lower_src
        or "/e2e/" in f"/{lower_path}"
        or "/web/" in f"/{lower_path}"
    ):
        return LayerType.WEB
    if "httpx" in lower_src or "qamesh_httpx_client" in lower_src or "/api/" in f"/{lower_path}":
        return LayerType.API
    return LayerType.CORE


def _scan_python_test_file(path: Path, root_dir: Path) -> DiscoveredTestFile | None:
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError):
        return None

    tests: list[str] = []
    routes: list[str] = []

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            tests.append(node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and item.name.startswith("test_"):
                    tests.append(f"{node.name}::{item.name}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in {"goto", *_HTTP_METHODS} and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    routes.append(arg0.value)

    rel = path.relative_to(root_dir).as_posix()
    layer = _infer_python_layer(rel, source)
    return DiscoveredTestFile(
        path=rel,
        framework="pytest",
        layer=layer,
        tests=tests,
        routes=sorted(set(routes)),
    )


def _scan_ts_test_file(path: Path, root_dir: Path) -> DiscoveredTestFile | None:
    try:
        source = path.read_text(encoding="utf-8")
    except OSError:
        return None

    tests = [match.group(2) for match in _TS_TEST_RE.finditer(source)]
    routes = sorted(
        {
            *(match.group(2) for match in _TS_GOTO_RE.finditer(source)),
            *(match.group(2) for match in _TS_FETCH_RE.finditer(source)),
        }
    )
    rel = path.relative_to(root_dir).as_posix()
    return DiscoveredTestFile(
        path=rel,
        framework="playwright_ts",
        layer=LayerType.WEB,
        tests=tests,
        routes=routes,
    )


def _routes_from_config(config: QAMeshConfig) -> list[DiscoveredRoute]:
    routes: list[DiscoveredRoute] = []

    pw_cfg = config.engines.get("playwright")
    if pw_cfg is not None:
        base_url = pw_cfg.options.get("base_url")
        scenarios = pw_cfg.options.get("scenarios")
        if isinstance(scenarios, list):
            for raw_sc in cast(list[object], scenarios):
                if not isinstance(raw_sc, dict):
                    continue
                sc = cast(dict[str, Any], raw_sc)
                sc_name = str(sc.get("name") or "scenario")
                sc_url = sc.get("url")
                if isinstance(sc_url, str) and sc_url:
                    routes.append(
                        DiscoveredRoute(
                            route=sc_url,
                            method="GET",
                            layer=LayerType.WEB,
                            source="qamesh.yaml:engines.playwright",
                            test_case=sc_name,
                        )
                    )
                raw_actions = sc.get("actions")
                if isinstance(raw_actions, list):
                    for raw_act in cast(list[object], raw_actions):
                        if not isinstance(raw_act, dict):
                            continue
                        act = cast(dict[str, Any], raw_act)
                        if act.get("action") == "goto" and isinstance(act.get("url"), str):
                            routes.append(
                                DiscoveredRoute(
                                    route=str(act["url"]),
                                    method="GET",
                                    layer=LayerType.WEB,
                                    source="qamesh.yaml:engines.playwright",
                                    test_case=sc_name,
                                )
                            )
        elif isinstance(base_url, str) and base_url:
            routes.append(
                DiscoveredRoute(
                    route=base_url,
                    method="GET",
                    layer=LayerType.WEB,
                    source="qamesh.yaml:engines.playwright",
                    test_case="smoke_base_url",
                )
            )

    api_cfg = config.engines.get("api")
    if api_cfg is not None:
        raw_reqs = api_cfg.options.get("requests")
        if isinstance(raw_reqs, list):
            for raw_req in cast(list[object], raw_reqs):
                if not isinstance(raw_req, dict):
                    continue
                req = cast(dict[str, Any], raw_req)
                url_val = req.get("url")
                if isinstance(url_val, str) and url_val:
                    routes.append(
                        DiscoveredRoute(
                            route=url_val,
                            method=str(req.get("method") or "GET").upper(),
                            layer=LayerType.API,
                            source="qamesh.yaml:engines.api",
                            test_case=str(req.get("name") or url_val),
                        )
                    )

    a11y_cfg = config.engines.get("accessibility")
    if a11y_cfg is not None:
        raw_targets = a11y_cfg.options.get("targets")
        if isinstance(raw_targets, list):
            for raw_target in cast(list[object], raw_targets):
                if not isinstance(raw_target, dict):
                    continue
                target = cast(dict[str, Any], raw_target)
                t_url = target.get("url")
                if isinstance(t_url, str) and t_url:
                    routes.append(
                        DiscoveredRoute(
                            route=t_url,
                            method="GET",
                            layer=LayerType.ACCESSIBILITY,
                            source="qamesh.yaml:engines.accessibility",
                            test_case=str(target.get("name") or t_url),
                        )
                    )
        elif isinstance(a11y_cfg.options.get("base_url"), str):
            routes.append(
                DiscoveredRoute(
                    route=str(a11y_cfg.options["base_url"]),
                    method="GET",
                    layer=LayerType.ACCESSIBILITY,
                    source="qamesh.yaml:engines.accessibility",
                    test_case="home",
                )
            )

    mobile_cfg = config.engines.get("mobile")
    if mobile_cfg is not None:
        raw_scenarios = mobile_cfg.options.get("scenarios")
        if isinstance(raw_scenarios, list):
            for raw_sc in cast(list[object], raw_scenarios):
                if not isinstance(raw_sc, dict):
                    continue
                sc = cast(dict[str, Any], raw_sc)
                sc_name = str(sc.get("name") or "mobile_scenario")
                raw_actions = sc.get("actions")
                if isinstance(raw_actions, list):
                    for raw_act in cast(list[object], raw_actions):
                        if not isinstance(raw_act, dict):
                            continue
                        act = cast(dict[str, Any], raw_act)
                        if act.get("action") == "open_url" and isinstance(act.get("url"), str):
                            routes.append(
                                DiscoveredRoute(
                                    route=str(act["url"]),
                                    method="DEEP_LINK",
                                    layer=LayerType.MOBILE,
                                    source="qamesh.yaml:engines.mobile",
                                    test_case=sc_name,
                                )
                            )

    k6_cfg = config.engines.get("k6")
    if k6_cfg is not None:
        raw_profiles = k6_cfg.options.get("profiles")
        if isinstance(raw_profiles, list):
            for raw_prof in cast(list[object], raw_profiles):
                if not isinstance(raw_prof, dict):
                    continue
                prof = cast(dict[str, Any], raw_prof)
                t_url = prof.get("target_url")
                if isinstance(t_url, str) and t_url:
                    routes.append(
                        DiscoveredRoute(
                            route=t_url,
                            method="LOAD",
                            layer=LayerType.PERFORMANCE,
                            source="qamesh.yaml:engines.k6",
                            test_case=str(prof.get("name") or t_url),
                        )
                    )

    explore_cfg = config.engines.get("explore")
    if explore_cfg is not None:
        raw_starts = explore_cfg.options.get("start_urls")
        if isinstance(raw_starts, list):
            for raw_u in cast(list[object], raw_starts):
                if isinstance(raw_u, str) and raw_u:
                    routes.append(
                        DiscoveredRoute(
                            route=raw_u,
                            method="EXPLORE",
                            layer=LayerType.EXPLORATORY,
                            source="qamesh.yaml:engines.explore",
                            test_case=raw_u,
                        )
                    )
    return routes


def inspect_project(
    *,
    config: QAMeshConfig,
    registry: PluginRegistry,
    store: RunStore,
    root_dir: Path | None = None,
    config_file: Path | None = None,
) -> ProjectInspection:
    """Return a redacted, deterministic overview of project config, engines, and test files."""
    resolved_root = (root_dir or Path.cwd()).resolve()
    resolved_cfg_file = config_file if config_file is not None else find_config_file(resolved_root)

    playwright_configs: list[str] = []
    test_files: list[DiscoveredTestFile] = []

    for path in _iter_workspace_files(resolved_root):
        if path.name in _TS_CONFIG_NAMES:
            playwright_configs.append(path.relative_to(resolved_root).as_posix())
        elif _is_python_test_file(path):
            scanned = _scan_python_test_file(path, resolved_root)
            if scanned is not None:
                test_files.append(scanned)
        elif _is_ts_test_file(path):
            scanned = _scan_ts_test_file(path, resolved_root)
            if scanned is not None:
                test_files.append(scanned)

    store.initialize()
    latest_runs = store.list_runs(limit=1)
    latest_run = latest_runs[0] if latest_runs else None

    redacted_config = cast(dict[str, Any], redact_secrets(config.model_dump(mode="json")))
    engines_meta = [meta.model_dump(mode="json") for meta in registry.list_engines()]

    return ProjectInspection(
        root_dir=str(resolved_root),
        config_file=str(resolved_cfg_file) if resolved_cfg_file is not None else None,
        project_name=config.project_name,
        environment=config.environment,
        config=redacted_config,
        registered_engines=engines_meta,
        configured_engines=list(config.engines.keys()),
        playwright_configs=sorted(playwright_configs),
        test_files=test_files,
        latest_run=latest_run,
    )


def discover_routes(
    *,
    config: QAMeshConfig,
    root_dir: Path | None = None,
    layer: LayerType | None = None,
    contains: str | None = None,
) -> RouteDiscoveryResult:
    """Discover web URLs and API endpoints statically from config and test trees."""
    resolved_root = (root_dir or Path.cwd()).resolve()
    routes: list[DiscoveredRoute] = list(_routes_from_config(config))
    sources_scanned = 1 if config.engines else 0

    for path in _iter_workspace_files(resolved_root):
        scanned: DiscoveredTestFile | None = None
        if _is_python_test_file(path):
            scanned = _scan_python_test_file(path, resolved_root)
        elif _is_ts_test_file(path):
            scanned = _scan_ts_test_file(path, resolved_root)

        if scanned is None:
            continue
        sources_scanned += 1
        for route in scanned.routes:
            routes.append(
                DiscoveredRoute(
                    route=route,
                    layer=scanned.layer,
                    source=scanned.path,
                )
            )

    deduped: dict[tuple[str, str | None, LayerType, str, str | None], DiscoveredRoute] = {}
    needle = contains.lower() if contains else None
    for item in routes:
        if layer is not None and item.layer != layer:
            continue
        if needle and needle not in item.route.lower():
            continue
        key = (item.route, item.method, item.layer, item.source, item.test_case)
        deduped[key] = item

    ordered = sorted(
        deduped.values(),
        key=lambda item: (item.layer.value, item.route, item.source),
    )
    return RouteDiscoveryResult(
        root_dir=str(resolved_root),
        sources_scanned=sources_scanned,
        total_routes=len(ordered),
        routes=ordered,
    )


def create_test_plan(
    *,
    config: QAMeshConfig,
    registry: PluginRegistry,
    root_dir: Path | None = None,
    engines: list[str] | None = None,
    target_layers: list[LayerType] | None = None,
    route_filter: str | None = None,
    test_filter: str | None = None,
    suite_name: str = "default",
) -> TestPlan:
    """Build a deterministic execution plan using configured engines and static test trees."""
    resolved_root = (root_dir or Path.cwd()).resolve()
    available_meta = {meta.name: meta for meta in registry.list_engines()}

    discovered_files: list[DiscoveredTestFile] = []
    playwright_configs: list[str] = []
    for path in _iter_workspace_files(resolved_root):
        if path.name in _TS_CONFIG_NAMES:
            playwright_configs.append(path.relative_to(resolved_root).as_posix())
        elif _is_python_test_file(path):
            if (scanned := _scan_python_test_file(path, resolved_root)) is not None:
                discovered_files.append(scanned)
        elif (
            _is_ts_test_file(path)
            and (scanned := _scan_ts_test_file(path, resolved_root)) is not None
        ):
            discovered_files.append(scanned)

    route_result = discover_routes(
        config=config,
        root_dir=resolved_root,
        contains=route_filter,
    )

    candidate_engines: list[str]
    if engines:
        candidate_engines = list(engines)
    elif config.engines:
        candidate_engines = [name for name, cfg in config.engines.items() if cfg.enabled]
    else:
        candidate_engines = []
        if any(f.layer == LayerType.API for f in discovered_files):
            candidate_engines.append("api")
        if playwright_configs or any(f.layer == LayerType.WEB for f in discovered_files):
            candidate_engines.append("playwright")
        if not candidate_engines and "dummy" in available_meta:
            candidate_engines.append("dummy")

    steps: list[PlannedStep] = []
    warnings: list[str] = []
    matched_tests: set[str] = set()
    matched_routes: set[str] = {r.route for r in route_result.routes}

    for eng_name in candidate_engines:
        meta = available_meta.get(eng_name)
        if meta is None:
            warnings.append(f"Engine '{eng_name}' is not registered in PluginRegistry.")
            continue
        if target_layers and meta.layer not in target_layers:
            continue

        layer_routes = [r for r in route_result.routes if r.layer == meta.layer]
        layer_files = [f for f in discovered_files if f.layer == meta.layer]

        filters: list[str] = []
        if test_filter:
            filters.append(test_filter)
        elif route_filter:
            for r in layer_routes:
                if r.test_case:
                    filters.append(r.test_case)

        options_override: dict[str, Any] = {}
        if eng_name == "api" and eng_name not in config.engines:
            api_py_paths = [f.path for f in layer_files if f.framework == "pytest"]
            if api_py_paths:
                options_override = {"mode": "pytest", "pytest_paths": api_py_paths}
        elif eng_name == "playwright" and eng_name not in config.engines:
            if playwright_configs:
                options_override = {"mode": "ts_bridge", "playwright_config": playwright_configs[0]}
            else:
                web_py_paths = [f.path for f in layer_files if f.framework == "pytest"]
                if web_py_paths:
                    options_override = {"mode": "pytest", "pytest_paths": web_py_paths}

        for f in layer_files:
            for t in f.tests:
                if not test_filter or test_filter.lower() in t.lower():
                    matched_tests.add(f"{f.path}::{t}")
        for r in layer_routes:
            if r.test_case:
                matched_tests.add(r.test_case)

        filter_flags = " ".join(f"--filter {flt}" for flt in filters)
        cli_cmd = f"qamesh run --engine {eng_name} --suite {suite_name}"
        if filter_flags:
            cli_cmd = f"{cli_cmd} {filter_flags}"

        rationale_parts = [f"layer={meta.layer.value}"]
        if layer_routes:
            rationale_parts.append(f"matched_routes={len(layer_routes)}")
        if layer_files:
            rationale_parts.append(f"test_files={len(layer_files)}")

        steps.append(
            PlannedStep(
                engine=eng_name,
                layer=meta.layer,
                suite_name=suite_name,
                test_filters=sorted(set(filters)),
                options_override=options_override,
                cli_command=cli_cmd,
                rationale="; ".join(rationale_parts),
            )
        )

    if not steps:
        warnings.append("No matching enabled engines or layers produced executable steps.")

    scope_desc = (
        f"layers={[layer.value for layer in target_layers]}"
        if target_layers
        else "all configured/discovered layers"
    )
    return TestPlan(
        project_name=config.project_name,
        environment=config.environment,
        scope=scope_desc,
        steps=steps,
        matched_routes=sorted(matched_routes),
        matched_tests=sorted(matched_tests),
        warnings=warnings,
    )


def identify_test_gaps(
    *,
    config: QAMeshConfig,
    store: RunStore,
    root_dir: Path | None = None,
    recent_run_limit: int = 20,
) -> dict[str, Any]:
    """Compare statically discovered routes against recent stored execution records."""
    resolved_root = (root_dir or Path.cwd()).resolve()
    discovery = discover_routes(config=config, root_dir=resolved_root)

    store.initialize()
    runs = store.list_runs(limit=recent_run_limit)
    executed_cases: set[str] = set()
    executed_urls: set[str] = set()
    covered_layers: set[str] = set()

    for r in runs:
        for ev in store.list_events(r.run_id):
            executed_cases.add(ev.test_case)
            covered_layers.add(ev.layer.value)
            url_meta = ev.metadata.get("url")
            if isinstance(url_meta, str) and url_meta:
                executed_urls.add(url_meta)

    untested_routes: list[dict[str, Any]] = []
    covered_routes: list[dict[str, Any]] = []
    for item in discovery.routes:
        is_covered = (
            (item.test_case is not None and item.test_case in executed_cases)
            or item.route in executed_cases
            or any(item.route in url for url in executed_urls)
        )
        entry = item.model_dump(mode="json")
        if is_covered:
            covered_routes.append(entry)
        else:
            untested_routes.append(entry)

    return {
        "root_dir": str(resolved_root),
        "runs_inspected": len(runs),
        "discovered_routes": discovery.total_routes,
        "covered_count": len(covered_routes),
        "gap_count": len(untested_routes),
        "covered_layers": sorted(covered_layers),
        "untested_routes": untested_routes,
        "covered_routes": covered_routes,
    }
