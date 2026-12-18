"""Official MCP Python SDK server exposing QAMesh discovery, execution, and investigation."""

from __future__ import annotations

import functools
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from qamesh import __version__
from qamesh.core.config import ConfigError, PermissionProfile
from qamesh.core.execution import (
    ExecutionPolicyError,
    ExecutionRunnerError,
    PermissionDeniedError,
    SessionLockError,
    SessionLockManager,
)
from qamesh.core.http_security import (
    is_allowed_host,
    is_allowed_origin,
    validate_http_bind_security,
    verify_bearer_authorization,
)
from qamesh.core.plugins import PluginRegistryError
from qamesh.core.storage import StorageError
from qamesh.mcp.service import QAMeshMCPService

_SERVER_INSTRUCTIONS = (
    "QAMesh MCP Control Plane: Always inspect deterministic project configuration, "
    "stored runs, W3C traceparent correlation, and artifact evidence before forming "
    "diagnoses. Never invent pass results or omit error fingerprints."
)

_EXPECTED_ERRORS = (
    ConfigError,
    ExecutionPolicyError,
    ExecutionRunnerError,
    PermissionDeniedError,
    PluginRegistryError,
    SessionLockError,
    StorageError,
    ValueError,
)


def create_mcp_server(
    *,
    config_path: Path | None = None,
    root_dir: Path | None = None,
    permission_profile: PermissionProfile | None = None,
    session_locks: SessionLockManager | None = None,
    debug: bool = False,
) -> Any:
    """Build and configure an official `mcp.server.MCPServer` instance for QAMesh."""
    try:
        import anyio
        from mcp.server import MCPServer
        from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
        from mcp.types import ToolAnnotations
    except ImportError as exc:
        raise RuntimeError(
            "MCP server dependencies are not installed. Install with: pip install 'qamesh[mcp]'"
        ) from exc

    service = QAMeshMCPService(
        config_path=config_path,
        root_dir=root_dir,
        permission_profile=permission_profile,
        session_locks=session_locks,
    )

    server = MCPServer(
        name="qamesh",
        title="QAMesh Quality Engineering Control Plane",
        description=(
            "Deterministic discovery, Playwright/API execution, cross-layer W3C trace "
            "correlation, and evidence-backed failure investigation."
        ),
        instructions=_SERVER_INSTRUCTIONS,
        version=__version__,
        debug=debug,
    )

    read_only_ann = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    execute_ann = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    )
    write_ann = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )
    author_ann = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    )

    async def _run_sync(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        try:
            call = functools.partial(func, *args, **kwargs)
            return await anyio.to_thread.run_sync(call)
        except _EXPECTED_ERRORS as exc:
            raise ToolError(str(exc)) from exc

    # ------------------------------------------------------------------
    # Discovery & Planning Tools
    # ------------------------------------------------------------------

    @server.tool(
        name="inspect_project",
        title="Inspect Project",
        description=(
            "Inspect the QAMesh workspace: redacted config, registered/configured engines, "
            "discovered pytest/Playwright test files, and latest stored run."
        ),
        annotations=read_only_ann,
    )
    async def inspect_project_tool() -> dict[str, Any]:
        return await _run_sync(service.inspect_project)

    @server.tool(
        name="list_engines",
        title="List Engines",
        description="List registered QAMesh engine adapters, config status, and installed extras.",
        annotations=read_only_ann,
    )
    async def list_engines_tool() -> dict[str, Any]:
        return await _run_sync(service.list_engines)

    @server.tool(
        name="discover_routes",
        title="Discover Routes",
        description=(
            "Statically discover web URLs and API endpoints across qamesh.yaml, pytest files, "
            "and Playwright TypeScript specs without executing user code."
        ),
        annotations=read_only_ann,
    )
    async def discover_routes_tool(
        layer: str | None = None,
        contains: str | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(service.discover_routes, layer=layer, contains=contains)

    @server.tool(
        name="create_test_plan",
        title="Create Test Plan",
        description=(
            "Generate a deterministic rule/filter execution plan across configured or "
            "discovered engines, layers, and routes."
        ),
        annotations=read_only_ann,
    )
    async def create_test_plan_tool(
        engines: list[str] | None = None,
        layers: list[str] | None = None,
        route_filter: str | None = None,
        test_filter: str | None = None,
        suite_name: str = "default",
    ) -> dict[str, Any]:
        return await _run_sync(
            service.create_test_plan,
            engines=engines,
            layers=layers,
            route_filter=route_filter,
            test_filter=test_filter,
            suite_name=suite_name,
        )

    @server.tool(
        name="identify_test_gaps",
        title="Identify Test Coverage Gaps",
        description=(
            "Compare statically discovered routes and tests against recent SQLite run "
            "history to highlight uncovered surfaces."
        ),
        annotations=read_only_ann,
    )
    async def identify_test_gaps_tool(recent_run_limit: int = 20) -> dict[str, Any]:
        return await _run_sync(service.identify_test_gaps, recent_run_limit=recent_run_limit)

    # ------------------------------------------------------------------
    # Execution Tools (Permission-gated & SessionLock-guarded)
    # ------------------------------------------------------------------

    @server.tool(
        name="run_suite",
        title="Run Suite",
        description=(
            "Execute one or more QAMesh engines deterministically, persist EventSchemaV1 "
            "records to SQLite, and return verified run facts and evidence paths."
        ),
        annotations=execute_ann,
    )
    async def run_suite_tool(
        engines: list[str] | None = None,
        suite_name: str = "default",
        test_filters: list[str] | None = None,
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
        options_override: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.run_suite,
            engines=engines,
            suite_name=suite_name,
            test_filters=test_filters,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
            options_override=options_override,
        )

    @server.tool(
        name="run_test",
        title="Run Single Test",
        description=(
            "Execute a filtered test case or scenario via QAMesh and return stored "
            "execution facts, trace ID, and artifact paths."
        ),
        annotations=execute_ann,
    )
    async def run_test_tool(
        test_filter: str,
        engine: str | None = None,
        suite_name: str = "default",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
        options_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.run_test,
            test_filter=test_filter,
            engine=engine,
            suite_name=suite_name,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
            options_override=options_override,
        )

    @server.tool(
        name="run_api_tests",
        title="Run API Tests",
        description=(
            "Execute the HTTPX/pytest API engine with W3C traceparent injection and "
            "secret-redacted network evidence persistence."
        ),
        annotations=execute_ann,
    )
    async def run_api_tests_tool(
        pytest_paths: list[str] | None = None,
        requests: list[dict[str, Any]] | None = None,
        base_url: str | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "api",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.run_api_tests,
            pytest_paths=pytest_paths,
            requests=requests,
            base_url=base_url,
            test_filters=test_filters,
            suite_name=suite_name,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
        )

    @server.tool(
        name="run_mobile_suite",
        title="Run Mobilewright Suite",
        description=(
            "Execute mobile scenarios via Mobilewright native mobilecli JSON-RPC or TS bridge "
            "with multi-device profile matrix and SessionLock device ownership."
        ),
        annotations=execute_ann,
    )
    async def run_mobile_suite_tool(
        scenarios: list[dict[str, Any]] | None = None,
        device_profiles: list[dict[str, Any]] | None = None,
        target_profiles: list[str] | None = None,
        ws_url: str | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "mobile",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.run_mobile_suite,
            scenarios=scenarios,
            device_profiles=device_profiles,
            target_profiles=target_profiles,
            ws_url=ws_url,
            test_filters=test_filters,
            suite_name=suite_name,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
        )

    @server.tool(
        name="scan_accessibility",
        title="Scan Accessibility & Geometry",
        description=(
            "Run in-session axe-core/WCAG + DOM geometry checks (overlap, clipping, touch "
            "targets, RTL) across device profiles, or invoke optional Pa11y audits."
        ),
        annotations=execute_ann,
    )
    async def scan_accessibility_tool(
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
        return await _run_sync(
            service.scan_accessibility,
            targets=targets,
            device_profiles=device_profiles,
            target_profiles=target_profiles,
            base_url=base_url,
            mode=mode,
            fail_on_impacts=fail_on_impacts,
            fail_on_geometry_issues=fail_on_geometry_issues,
            test_filters=test_filters,
            suite_name=suite_name,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
        )

    @server.tool(
        name="run_k6_profile",
        title="Run k6 Performance Profile",
        description=(
            "Execute Grafana k6 load/performance profiles with --summary-export, time-series "
            "aggregation, W3C traceparent injection, and SLA threshold gates."
        ),
        annotations=execute_ann,
    )
    async def run_k6_profile_tool(
        profiles: list[dict[str, Any]] | None = None,
        base_url: str | None = None,
        global_thresholds: list[dict[str, Any]] | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "perf",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.run_k6_profile,
            profiles=profiles,
            base_url=base_url,
            global_thresholds=global_thresholds,
            test_filters=test_filters,
            suite_name=suite_name,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
        )

    @server.tool(
        name="run_llm_evals",
        title="Run Unified AI Evals",
        description=(
            "Execute or normalize AI/LLM evaluations across DeepEval, Ragas, Promptfoo CLI, "
            "and deterministic scoring into unified EvalResult events."
        ),
        annotations=execute_ann,
    )
    async def run_llm_evals_tool(
        cases: list[dict[str, Any]] | None = None,
        mode: str | None = None,
        pass_threshold: float | None = None,
        test_filters: list[str] | None = None,
        suite_name: str = "evals",
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.run_llm_evals,
            cases=cases,
            mode=mode,
            pass_threshold=pass_threshold,
            test_filters=test_filters,
            suite_name=suite_name,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
        )

    @server.tool(
        name="explore_device",
        title="Explore Web or Mobile Device Swarm",
        description=(
            "Run autonomous Explore -> Capture persona exploration across browser viewports "
            "or mobilecli device profiles with Visual QA and SessionLock."
        ),
        annotations=execute_ann,
    )
    async def explore_device_tool(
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
        return await _run_sync(
            service.explore_device,
            start_urls=start_urls,
            personas=personas,
            mobile_ws_url=mobile_ws_url,
            mode=mode,
            compile_draft=compile_draft,
            fail_on_visual_issues=fail_on_visual_issues,
            suite_name=suite_name,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
        )

    @server.tool(
        name="analyse_visual_accessibility",
        title="Analyse Visual & Accessibility Quality",
        description=(
            "Perform bounding-box geometry, broken/occluded UI detection, and WCAG rules on "
            "a live page viewport."
        ),
        annotations=execute_ann,
    )
    async def analyse_visual_accessibility_tool(
        url: str,
        viewport_width: int = 1280,
        viewport_height: int = 720,
        rtl: bool = False,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.analyse_visual_accessibility,
            url=url,
            viewport_width=viewport_width,
            viewport_height=viewport_height,
            rtl=rtl,
            trace_id=trace_id,
        )

    @server.tool(
        name="replay_exploration",
        title="Replay Exploration with Non-Silent Healing",
        description=(
            "Replay a captured ExplorationTrace deterministically. Broken selectors stay FAILED "
            "while emitting pending HealingProposals with unified diffs."
        ),
        annotations=execute_ann,
    )
    async def replay_exploration_tool(
        trace_path: str,
        trace_id: str | None = None,
        timeout_seconds: float | None = None,
        continue_on_error: bool = False,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.replay_exploration,
            trace_path=trace_path,
            trace_id=trace_id,
            timeout_seconds=timeout_seconds,
            continue_on_error=continue_on_error,
        )

    @server.tool(
        name="approve_healing_proposal",
        title="Approve or Apply Self-Healing Proposal",
        description=(
            "Explicitly review/approve, reject, or apply a HealingProposal without mutating "
            "historical run failures. Requires permission profile 'author' and a valid "
            "out-of-band approval_token; apply_patch=True requires prior 'approved' status."
        ),
        annotations=author_ann,
    )
    async def approve_healing_proposal_tool(
        proposal_path: str,
        proposal_id: str | None = None,
        decision: str = "approved",
        target_file: str | None = None,
        apply_patch: bool = False,
        approved: bool = False,
        approval_token: str | None = None,
        approver: str | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.approve_healing_proposal,
            proposal_path=proposal_path,
            proposal_id=proposal_id,
            decision=decision,
            target_file=target_file,
            apply_patch=apply_patch,
            approved=approved,
            approval_token=approval_token,
            approver=approver,
        )

    @server.tool(
        name="generate_test_draft",
        title="Generate Test Draft from Exploration",
        description=(
            "Compile an ExplorationTrace into a pytest or YAML test draft. Writing files to "
            "allowed test directories requires permission profile 'author' and a valid "
            "out-of-band approval_token."
        ),
        annotations=author_ann,
    )
    async def generate_test_draft_tool(
        trace_path: str,
        draft_format: str = "pytest",
        test_name: str | None = None,
        output_path: str | None = None,
        approved: bool = False,
        approval_token: str | None = None,
        approver: str | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.generate_test_draft,
            trace_path=trace_path,
            draft_format=draft_format,
            test_name=test_name,
            output_path=output_path,
            approved=approved,
            approval_token=approval_token,
            approver=approver,
        )

    # ------------------------------------------------------------------
    # Investigation & Reporting Tools
    # ------------------------------------------------------------------

    @server.tool(
        name="inspect_failure",
        title="Inspect Failure",
        description=(
            "Retrieve confirmed failure facts, stack trace, error fingerprint, "
            "traceparent, and redacted evidence excerpts for a failed event."
        ),
        annotations=read_only_ann,
    )
    async def inspect_failure_tool(
        run_id: str | None = None,
        event_id: str | None = None,
        fingerprint: str | None = None,
        max_excerpt_bytes: int | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.inspect_failure,
            run_id=run_id,
            event_id=event_id,
            fingerprint=fingerprint,
            max_excerpt_bytes=max_excerpt_bytes,
        )

    @server.tool(
        name="correlate_evidence",
        title="Correlate Evidence",
        description=(
            "Correlate browser, API, and core events sharing a W3C trace_id or run_id, "
            "including traceparent links and evidence excerpts."
        ),
        annotations=read_only_ann,
    )
    async def correlate_evidence_tool(
        run_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(service.correlate_evidence, run_id=run_id, trace_id=trace_id)

    @server.tool(
        name="cluster_failures",
        title="Cluster Failures",
        description="Group failed and errored events deterministically by error_fingerprint.",
        annotations=read_only_ann,
    )
    async def cluster_failures_tool(
        run_id: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        return await _run_sync(service.cluster_failures, run_id=run_id, limit=limit)

    @server.tool(
        name="get_run_summary",
        title="Get Run Summary",
        description="Return persisted RunRecord summary, layer counts, clusters, and spans.",
        annotations=read_only_ann,
    )
    async def get_run_summary_tool(run_id: str | None = None) -> dict[str, Any]:
        return await _run_sync(service.get_run_summary, run_id=run_id)

    @server.tool(
        name="get_quality_trends",
        title="Get Quality Trends",
        description="Compute pass rates, durations, layer rates, and top failure fingerprints.",
        annotations=read_only_ann,
    )
    async def get_quality_trends_tool(limit: int = 20) -> dict[str, Any]:
        return await _run_sync(service.get_quality_trends, limit=limit)

    @server.tool(
        name="compare_devices",
        title="Compare Device Profiles",
        description=(
            "Compare pass rates, durations, and accessibility/geometry issue counts across "
            "persisted mobile and viewport device profiles."
        ),
        annotations=read_only_ann,
    )
    async def compare_devices_tool(
        run_id: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        return await _run_sync(service.compare_devices, run_id=run_id, limit=limit)

    @server.tool(
        name="analyze_flakiness",
        title="Analyze Test Flakiness",
        description=(
            "Detect chronologically flaky vs consistently failing tests across recent runs."
        ),
        annotations=read_only_ann,
    )
    async def analyze_flakiness_tool(
        limit: int = 30,
        engine: str | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(service.analyze_flakiness, limit=limit, engine=engine)

    @server.tool(
        name="select_risk_tests",
        title="Select Risk-Based Tests",
        description=(
            "Rank and prioritize candidate tests using changed-file proximity, recent failures, "
            "and historical flakiness."
        ),
        annotations=read_only_ann,
    )
    async def select_risk_tests_tool(
        changed_files: list[str] | None = None,
        history_limit: int = 30,
        max_tests: int | None = None,
        min_risk_score: float = 0.0,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.select_risk_tests,
            changed_files=changed_files,
            history_limit=history_limit,
            max_tests=max_tests,
            min_risk_score=min_risk_score,
        )

    @server.tool(
        name="list_notifiers",
        title="List Registered Notifiers",
        description="List discovered NotifierPlugins (Slack, Teams, Jira, GitHub) and status.",
        annotations=read_only_ann,
    )
    async def list_notifiers_tool() -> dict[str, Any]:
        return await _run_sync(service.list_notifiers)

    @server.tool(
        name="open_report",
        title="Open Run Report",
        description=(
            "Render a deterministic Markdown, text, or JSON report for a stored run "
            "(optionally writing within workspace when execution profile permits)."
        ),
        annotations=write_ann,
    )
    async def open_report_tool(
        run_id: str | None = None,
        report_format: str = "markdown",
        output_path: str | None = None,
    ) -> dict[str, Any]:
        return await _run_sync(
            service.open_report,
            run_id=run_id,
            report_format=report_format,
            output_path=output_path,
        )

    # ------------------------------------------------------------------
    # MCP Resources
    # ------------------------------------------------------------------

    @server.resource(
        "qamesh://config",
        name="qamesh_config",
        title="QAMesh Configuration (Redacted)",
        description="Validated QAMesh workspace configuration with secrets redacted.",
        mime_type="application/json",
    )
    async def config_resource() -> str:
        try:
            return await anyio.to_thread.run_sync(service.read_config_resource)
        except _EXPECTED_ERRORS as exc:
            raise ResourceNotFoundError(str(exc)) from exc

    @server.resource(
        "qamesh://engines",
        name="qamesh_engines",
        title="Registered QAMesh Engines",
        description="Metadata, capabilities, and dependency readiness for QAMesh engines.",
        mime_type="application/json",
    )
    async def engines_resource() -> str:
        return await anyio.to_thread.run_sync(service.read_engines_resource)

    @server.resource(
        "qamesh://runs/latest",
        name="qamesh_latest_run",
        title="Latest QAMesh Run",
        description="Most recent persisted run report from SQLite.",
        mime_type="application/json",
    )
    async def latest_run_resource() -> str:
        return await anyio.to_thread.run_sync(service.read_latest_run_resource)

    @server.resource(
        "qamesh://runs/{run_id}",
        name="qamesh_run_by_id",
        title="QAMesh Run Details",
        description="Persisted RunRecord, layer breakdown, clusters, and trace spans for run_id.",
        mime_type="application/json",
    )
    async def run_by_id_resource(run_id: str) -> str:
        try:
            return await anyio.to_thread.run_sync(
                functools.partial(service.read_run_resource, run_id)
            )
        except _EXPECTED_ERRORS as exc:
            raise ResourceNotFoundError(str(exc)) from exc

    @server.resource(
        "qamesh://devices",
        name="qamesh_devices",
        title="Configured & Observed Device Profiles",
        description="Configured mobile/accessibility profiles and recently observed device_info.",
        mime_type="application/json",
    )
    async def devices_resource() -> str:
        return await anyio.to_thread.run_sync(service.read_devices_resource)

    @server.resource(
        "qamesh://coverage",
        name="qamesh_coverage",
        title="Static Route vs Execution Coverage",
        description="Discovered routes compared against recent persisted execution history.",
        mime_type="application/json",
    )
    async def coverage_resource() -> str:
        return await anyio.to_thread.run_sync(service.read_coverage_resource)

    @server.resource(
        "qamesh://trends",
        name="qamesh_trends",
        title="QAMesh Historical Quality Trends",
        description="Aggregated pass rates, layer stability, and top error fingerprints.",
        mime_type="application/json",
    )
    async def trends_resource() -> str:
        return await anyio.to_thread.run_sync(service.read_trends_resource)

    @server.resource(
        "qamesh://flakiness",
        name="qamesh_flakiness",
        title="QAMesh Flakiness Intelligence",
        description="Chronological test transition counts and stability classifications.",
        mime_type="application/json",
    )
    async def flakiness_resource() -> str:
        return await anyio.to_thread.run_sync(service.read_flakiness_resource)

    # ------------------------------------------------------------------
    # MCP Prompts
    # ------------------------------------------------------------------

    @server.prompt(
        name="investigate-failure",
        title="Investigate QAMesh Failure",
        description="Step-by-step evidence-backed root cause analysis prompt for a test failure.",
    )
    def investigate_failure_prompt(
        run_id: str = "",
        fingerprint: str = "",
    ) -> str:
        target_clause = []
        if run_id:
            target_clause.append(f"run_id='{run_id}'")
        if fingerprint:
            target_clause.append(f"fingerprint='{fingerprint}'")
        scope = ", ".join(target_clause) or "the most recent failure"
        return (
            f"Investigate {scope} using QAMesh MCP tools:\n"
            "1. Call `inspect_failure` and `correlate_evidence` to gather confirmed execution "
            "facts.\n"
            "2. Call `cluster_failures` to see if this `error_fingerprint` recurs across runs.\n"
            "3. Present two distinct sections in your analysis:\n"
            "   - **Confirmed Facts:** exact status, traceparent, HTTP status/console/stack "
            "trace, and `evidence_paths` observed from stored artifacts.\n"
            "   - **Hypotheses & Next Verification:** candidate root causes clearly labeled as "
            "hypotheses, plus the exact deterministic `run_test` / `run_suite` command to "
            "re-verify.\n"
            "Never assume or report a pass without an executed SQLite run record."
        )

    @server.prompt(
        name="plan-regression-run",
        title="Plan Regression Run",
        description="Structured workflow to discover routes and build a deterministic test plan.",
    )
    def plan_regression_run_prompt(
        goal: str = "Verify critical Web and API user journeys",
        layers: str = "web,api",
    ) -> str:
        return (
            f"Plan a deterministic QAMesh regression run for goal: '{goal}' (layers: {layers}).\n"
            "1. Call `inspect_project` and `list_engines` to verify configured engines and "
            "tools.\n"
            "2. Call `discover_routes` across target layers to enumerate static endpoints and "
            "pages.\n"
            "3. Call `create_test_plan` to generate the minimal deterministic execution plan.\n"
            "4. Present the plan (engines, filters, rationale, CLI commands) and execute via "
            "`run_suite` only if the active permission profile permits execution."
        )

    @server.prompt(
        name="release-readiness-summary",
        title="Release Readiness Summary",
        description="Evidence-based quality readiness assessment from persisted runs and trends.",
    )
    def release_readiness_summary_prompt(
        run_id: str = "",
        window: int = 10,
    ) -> str:
        target = f"run_id='{run_id}'" if run_id else "the latest run"
        return (
            f"Evaluate release readiness around {target} across the last {window} runs:\n"
            f"1. Call `get_run_summary` and `get_quality_trends` (limit={window}).\n"
            "2. Call `cluster_failures` to inspect unresolved error fingerprints.\n"
            "3. Report pass rate, per-layer stability, blocking failures with confirmed evidence "
            "paths, and an explicit GO / NO-GO recommendation grounded strictly in stored facts."
        )

    @server.prompt(
        name="accessibility-audit",
        title="Accessibility & Geometry Audit",
        description=(
            "Structured workflow to audit routes across device profiles and inspect evidence."
        ),
    )
    def accessibility_audit_prompt(
        target_url: str = "",
    ) -> str:
        scope = f"'{target_url}'" if target_url else "configured accessibility targets"
        return (
            f"Run a deterministic accessibility and DOM geometry audit for {scope}:\n"
            "1. Call `scan_accessibility` across desktop and mobile device profiles.\n"
            "2. Call `inspect_failure` and `compare_devices` to separate confirmed WCAG/axe "
            "violations, overlap/clipping/touch-target/RTL issues, and device regressions.\n"
            "3. Cite exact rule IDs, element selectors, and `accessibility-audit.json` evidence "
            "paths; never claim full WCAG compliance from screenshot inspection alone."
        )

    @server.prompt(
        name="exploratory-charter",
        title="Exploratory Swarm & Visual QA Charter",
        description="Structured workflow for persona exploration, visual QA, and draft generation.",
    )
    def exploratory_charter_prompt(
        target_url: str = "",
        persona_goal: str = "Verify primary navigation and forms across desktop and mobile",
    ) -> str:
        scope = target_url or "configured start URLs"
        return (
            f"Run an exploratory charter on {scope} (goal: '{persona_goal}'):\n"
            "1. Call `identify_test_gaps` to see untested routes.\n"
            "2. Call `explore_device` with desktop and mobile personas to capture traces, "
            "screenshots, and Visual QA findings.\n"
            "3. Call `generate_test_draft` to produce a reviewable pytest/YAML draft (writing "
            "only under `author` profile with explicit approval).\n"
            "4. If replaying an existing trace (`replay_exploration`), inspect any failing "
            "selectors alongside pending `HealingProposal` diffs without hiding failures."
        )

    @server.prompt(
        name="eval-regression-review",
        title="AI Eval Regression Review",
        description="Assess DeepEval/Ragas/Promptfoo EvalResult trends and threshold failures.",
    )
    def eval_regression_review_prompt(run_id: str = "") -> str:
        scope = f"run_id='{run_id}'" if run_id else "recent eval runs"
        return (
            f"Review AI/LLM evaluation quality for {scope}:\n"
            "1. Call `get_run_summary` and `inspect_failure` to examine normalized EvalResult "
            "metrics (faithfulness, token_f1, context_groundedness, latency, cost).\n"
            "2. Call `get_quality_trends` to spot score regressions across runs.\n"
            "3. Report confirmed metric scores and failed thresholds with evidence JSON paths."
        )

    server._qamesh_service = service  # type: ignore[attr-defined]
    return server


class _MCPHttpSecurityMiddleware:
    """ASGI middleware enforcing Host, Origin, and optional Bearer authentication."""

    def __init__(
        self,
        app: Any,
        *,
        bound_host: str,
        auth_token: str | None,
        allowed_hosts: Sequence[str],
        allowed_origins: Sequence[str],
    ) -> None:
        self.app = app
        self.bound_host = bound_host
        self.auth_token = auth_token
        self.allowed_hosts = tuple(allowed_hosts)
        self.allowed_origins = tuple(allowed_origins)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        from starlette.datastructures import Headers
        from starlette.responses import JSONResponse

        headers = Headers(scope=scope)
        host_hdr = headers.get("host")
        if not is_allowed_host(
            host_hdr,
            bound_host=self.bound_host,
            extra_allowed_hosts=self.allowed_hosts,
        ):
            resp = JSONResponse({"error": "Invalid Host header"}, status_code=421)
            await resp(scope, receive, send)
            return

        origin_hdr = headers.get("origin")
        if not is_allowed_origin(
            origin_hdr,
            host_header=host_hdr,
            bound_host=self.bound_host,
            extra_allowed_origins=self.allowed_origins,
        ):
            resp = JSONResponse({"error": "Forbidden Origin header"}, status_code=403)
            await resp(scope, receive, send)
            return

        if self.auth_token is not None and not verify_bearer_authorization(
            headers.get("authorization"),
            self.auth_token,
        ):
            resp = JSONResponse(
                {"error": "Unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


def create_mcp_http_app(
    server: Any,
    *,
    host: str = "127.0.0.1",
    streamable_http_path: str = "/mcp",
    auth_token: str | None = None,
    allow_insecure_remote: bool = False,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
) -> Any:
    """Wrap MCP streamable-http ASGI app with bind validation, Host/Origin checks, and auth."""
    cfg_allow_insecure = False
    cfg_origins: list[str] = []
    cfg_hosts: list[str] = []
    cfg_env = "local"
    svc = getattr(server, "_qamesh_service", None)
    if svc is not None:
        cfg, _, _ = svc.load_config_and_policy()
        cfg_allow_insecure = cfg.mcp.allow_insecure_remote
        cfg_origins = list(cfg.mcp.allowed_origins)
        cfg_hosts = list(cfg.mcp.allowed_hosts)
        cfg_env = cfg.environment

    merged_origins = tuple([*cfg_origins, *allowed_origins])
    merged_hosts = tuple([*cfg_hosts, *allowed_hosts])
    effective_allow_insecure = allow_insecure_remote or cfg_allow_insecure
    resolved_token = validate_http_bind_security(
        host=host,
        auth_token=auth_token,
        allow_insecure_remote=effective_allow_insecure,
        allowed_hosts=merged_hosts,
        environment=cfg_env,
        service_name="QAMesh MCP server",
    )

    from mcp.server.transport_security import TransportSecuritySettings

    # Disable the SDK's built-in Host/Origin middleware so QAMesh's outer
    # _MCPHttpSecurityMiddleware acts as the single authoritative policy validator.
    starlette_app = server.streamable_http_app(
        host=host,
        streamable_http_path=streamable_http_path,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return _MCPHttpSecurityMiddleware(
        starlette_app,
        bound_host=host,
        auth_token=resolved_token,
        allowed_hosts=merged_hosts,
        allowed_origins=merged_origins,
    )


def run_mcp_server(
    *,
    transport: Literal["stdio", "streamable-http"] = "stdio",
    host: str = "127.0.0.1",
    port: int = 8765,
    config_path: Path | None = None,
    root_dir: Path | None = None,
    permission_profile: PermissionProfile | None = None,
    auth_token: str | None = None,
    allow_insecure_remote: bool = False,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
    debug: bool = False,
) -> None:
    """Create and run the QAMesh MCP server over stdio or streamable-http."""
    server = create_mcp_server(
        config_path=config_path,
        root_dir=root_dir,
        permission_profile=permission_profile,
        debug=debug,
    )
    if transport == "streamable-http":
        import uvicorn

        app = create_mcp_http_app(
            server,
            host=host,
            auth_token=auth_token,
            allow_insecure_remote=allow_insecure_remote,
            allowed_origins=allowed_origins,
            allowed_hosts=allowed_hosts,
        )
        uvicorn.run(
            app,
            host=host,
            port=port,
            log_level=str(server.settings.log_level).lower(),
        )
    else:
        server.run(transport="stdio")
