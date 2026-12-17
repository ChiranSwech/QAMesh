"""Core execution logic for Explore -> Capture, Mobile Swarm, and Replay + Healing."""

from __future__ import annotations

import asyncio
import json
import re
import urllib.parse
from contextlib import nullcontext, suppress
from pathlib import Path
from typing import Any, Literal

from qamesh.core.config import redact_secrets
from qamesh.core.contracts.engine import EngineContext
from qamesh.core.events.schema_v1 import EvidenceKind, EvidenceRef
from qamesh.core.events.trace import (
    TRACEPARENT_HEADER,
    TRACESTATE_HEADER,
    extract_origin,
    format_traceparent,
    format_tracestate,
    should_propagate_trace,
)
from qamesh.core.execution.context import compute_file_sha256
from qamesh.engines.explore.healing import extract_dom_candidates, propose_non_silent_healing
from qamesh.engines.explore.models import (
    CapturedExplorationStep,
    DOMCandidate,
    ExplorationTrace,
    ExploreEngineOptions,
    HealingProposal,
    PersonaSpec,
)
from qamesh.engines.explore.visual_qa import analyze_page_visual_qa
from qamesh.engines.mobilewright.models import MobileActionSpec, MobileDeviceProfile
from qamesh.engines.mobilewright.ws_rpc import MobileCLIRPCClient


def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")[:70] or "step"


def _same_origin(url_a: str, url_b: str) -> bool:
    pa = urllib.parse.urlparse(url_a)
    pb = urllib.parse.urlparse(url_b)
    return pa.scheme.lower() == pb.scheme.lower() and pa.netloc.lower() == pb.netloc.lower()


def _pick_next_candidate(
    candidates: list[DOMCandidate],
    interacted_selectors: set[str],
    filled_selectors: set[str],
    strategy: str,
) -> tuple[str, DOMCandidate, str | None] | None:
    # Prioritize un-filled inputs first, then interactive buttons, then same-origin links
    for cand in candidates:
        if cand.tag in {"input", "textarea"} and cand.selector not in filled_selectors:
            return ("fill", cand, cand.selector)

    clickable = [c for c in candidates if c.tag in {"button", "a"} or c.role in {"button", "link"}]
    if strategy == "breadth_first":
        clickable.sort(key=lambda c: (0 if c.href else 1, c.selector))
    else:
        clickable.sort(key=lambda c: (0 if not c.href else 1, c.selector))

    for cand in clickable:
        if cand.selector in interacted_selectors:
            continue
        return ("click", cand, None)

    return None


def run_web_persona_exploration(
    *,
    start_url: str,
    persona: PersonaSpec,
    opts: ExploreEngineOptions,
    trace_id: str,
    run_id: str,
    span_id: str,
    artifacts_root: Path,
    context: EngineContext,
) -> tuple[ExplorationTrace, list[EvidenceRef], list[dict[str, Any]]]:
    """Execute Explore -> Capture -> Visual QA for one browser persona session."""
    from playwright.sync_api import sync_playwright

    lock_resource = f"explore:{persona.name}:{opts.session_id or span_id}"
    lock_ctx = (
        context.session_locks.hold(lock_resource, run_id)
        if context.session_locks is not None
        else nullcontext()
    )

    persona_dir = artifacts_root / _safe_slug(f"{persona.name}_{span_id}")
    persona_dir.mkdir(parents=True, exist_ok=True)
    evidence_refs: list[EvidenceRef] = []
    all_visual_issues: list[dict[str, Any]] = []
    steps: list[CapturedExplorationStep] = []
    visited_urls: list[str] = []

    with lock_ctx:
        pw = sync_playwright().start()
        browser = None
        try:
            launcher = getattr(pw, opts.browser)
            launch_kwargs: dict[str, Any] = {"headless": opts.headless}
            if opts.executable_path:
                launch_kwargs["executable_path"] = opts.executable_path
            if opts.channel:
                launch_kwargs["channel"] = opts.channel
            browser = launcher.launch(**launch_kwargs)

            rem_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
            effective_timeout_ms = (
                max(100, round(rem_s * 1000.0)) if rem_s is not None else opts.timeout_ms
            )
            browser_context = browser.new_context(
                viewport={"width": persona.viewport_width, "height": persona.viewport_height},
                is_mobile=persona.is_mobile,
                has_touch=persona.has_touch,
            )
            browser_context.set_default_timeout(effective_timeout_ms)
            traceparent = format_traceparent(trace_id, span_id)
            tracestate = format_tracestate(run_id)
            if opts.propagate_traceparent:
                allowed_origins: set[str] = {
                    origin
                    for item in [
                        opts.base_url,
                        start_url,
                        *opts.start_urls,
                        *opts.trace_propagate_origins,
                    ]
                    if (origin := extract_origin(item)) is not None
                }

                def _route_handler(route: Any, pw_req: Any) -> None:
                    if should_propagate_trace(
                        pw_req.url,
                        allowed_origins,
                        opts.trace_propagate_all,
                    ):
                        headers = dict(pw_req.headers)
                        lower_keys = {k.lower() for k in headers}
                        if TRACEPARENT_HEADER not in lower_keys:
                            headers[TRACEPARENT_HEADER] = traceparent
                        if TRACESTATE_HEADER not in lower_keys:
                            headers[TRACESTATE_HEADER] = tracestate
                        route.continue_(headers=headers)
                    else:
                        route.continue_()

                browser_context.route("**/*", _route_handler)
            page = browser_context.new_page()

            console_errors: list[str] = []
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda exc: console_errors.append(str(exc)))

            page.goto(start_url, wait_until="load", timeout=effective_timeout_ms)
            visited_urls.append(page.url)

            interacted: set[str] = set()
            filled: set[str] = set()

            if opts.run_visual_qa:
                init_bytes = (
                    page.screenshot(full_page=True)
                    if opts.capture_screenshots or opts.baseline_screenshot_path
                    else None
                )
                baseline = (
                    Path(opts.baseline_screenshot_path) if opts.baseline_screenshot_path else None
                )
                diff_out = persona_dir / "visual-diff.png" if baseline is not None else None
                qa0 = analyze_page_visual_qa(
                    page,
                    screenshot_bytes=init_bytes,
                    baseline_screenshot_path=baseline,
                    rtl=persona.rtl,
                    min_touch_target_px=44 if persona.is_mobile else 24,
                    ignore_selectors=opts.ignore_selectors,
                    ignore_regions=opts.ignore_regions,
                    pixel_threshold=opts.visual_pixel_threshold,
                    max_diff_ratio=opts.visual_max_diff_ratio,
                    diff_output_path=diff_out,
                )
                if init_bytes is not None and opts.capture_screenshots:
                    shot0 = persona_dir / "step_00_initial.png"
                    shot0.write_bytes(init_bytes)
                    evidence_refs.append(
                        EvidenceRef(
                            kind=EvidenceKind.SCREENSHOT,
                            path=str(shot0),
                            media_type="image/png",
                            sha256=compute_file_sha256(shot0),
                            description=f"Initial state ({persona.name})",
                        )
                    )
                shot_meta = qa0.get("screenshot_analysis")
                if isinstance(shot_meta, dict) and shot_meta.get("diff_path"):
                    diff_path = Path(str(shot_meta["diff_path"]))
                    if diff_path.is_file():
                        evidence_refs.append(
                            EvidenceRef(
                                kind=EvidenceKind.SCREENSHOT,
                                path=str(diff_path),
                                media_type="image/png",
                                sha256=compute_file_sha256(diff_path),
                                description=f"Visual diff mask ({persona.name})",
                            )
                        )
                all_visual_issues.extend(qa0["issues"])

            for step_num in range(1, persona.max_steps + 1):
                context.check_cancelled()
                step_rem = context.remaining_timeout(opts.timeout_ms / 1000.0)
                step_timeout_ms = (
                    max(100, round(step_rem * 1000.0)) if step_rem is not None else opts.timeout_ms
                )
                candidates = extract_dom_candidates(page)
                choice = _pick_next_candidate(candidates, interacted, filled, persona.strategy)
                if choice is None:
                    break

                act_kind, cand, _ = choice
                url_before = page.url
                step_errors_before = len(console_errors)

                fill_val: str | None = None
                if act_kind == "fill":
                    filled.add(cand.selector)
                    fill_val = (
                        persona.seed_inputs.get(cand.element_id)
                        or persona.seed_inputs.get(cand.name_attr)
                        or persona.seed_inputs.get("default")
                        or f"{persona.name}_input"
                    )
                    page.locator(cand.selector).first.fill(fill_val, timeout=step_timeout_ms)
                else:
                    interacted.add(cand.selector)
                    # Skip external origin links so exploration stays scoped cleanly
                    if (
                        cand.href
                        and cand.href.startswith(("http://", "https://"))
                        and not _same_origin(start_url, cand.href)
                    ):
                        continue
                    page.locator(cand.selector).first.click(timeout=step_timeout_ms)
                    with suppress(Exception):
                        page.wait_for_timeout(120)
                        page.wait_for_load_state("domcontentloaded", timeout=2000)
                        page.wait_for_load_state("networkidle", timeout=1500)

                url_after = page.url
                if url_after not in visited_urls:
                    visited_urls.append(url_after)

                shot_path_str: str | None = None
                step_shot_bytes: bytes | None = None
                if opts.capture_screenshots:
                    raw_shot = page.screenshot(full_page=True)
                    step_shot_bytes = bytes(raw_shot)
                    shot_file = persona_dir / f"step_{step_num:02d}_{_safe_slug(cand.selector)}.png"
                    shot_file.write_bytes(step_shot_bytes)
                    shot_path_str = str(shot_file)
                    evidence_refs.append(
                        EvidenceRef(
                            kind=EvidenceKind.SCREENSHOT,
                            path=shot_path_str,
                            media_type="image/png",
                            sha256=compute_file_sha256(shot_file),
                            description=(
                                f"Step {step_num} ({persona.name}): {act_kind} {cand.selector}"
                            ),
                        )
                    )

                step_visual_issues: list[dict[str, Any]] = []
                if opts.run_visual_qa:
                    try:
                        qa_res = analyze_page_visual_qa(
                            page,
                            screenshot_bytes=step_shot_bytes,
                            rtl=persona.rtl,
                            min_touch_target_px=44 if persona.is_mobile else 24,
                        )
                    except Exception:
                        with suppress(Exception):
                            page.wait_for_load_state("domcontentloaded", timeout=2000)
                        qa_res = analyze_page_visual_qa(
                            page,
                            screenshot_bytes=step_shot_bytes,
                            rtl=persona.rtl,
                            min_touch_target_px=44 if persona.is_mobile else 24,
                        )
                    step_visual_issues = list(qa_res["issues"])
                    all_visual_issues.extend(step_visual_issues)

                steps.append(
                    CapturedExplorationStep(
                        step_index=step_num,
                        persona=persona.name,
                        url_before=url_before,
                        url_after=url_after,
                        action="fill" if act_kind == "fill" else "click",
                        selector=cand.selector,
                        fallback_selectors=cand.fallback_selectors,
                        value=fill_val,
                        element_text=cand.text or cand.aria_label or None,
                        element_tag=cand.tag,
                        bbox=cand.bbox or None,
                        screenshot_path=shot_path_str,
                        console_errors=console_errors[step_errors_before:],
                        visual_issues=step_visual_issues,
                    )
                )

            browser_context.close()
        finally:
            if browser is not None:
                browser.close()
            pw.stop()

    trace = ExplorationTrace(
        target_url=start_url,
        persona=persona.name,
        device_info=persona.to_device_info(),
        visited_urls=visited_urls,
        steps=steps,
        visual_issue_count=len(all_visual_issues),
        summary={
            "steps_captured": len(steps),
            "urls_visited": len(visited_urls),
            "visual_issues": len(all_visual_issues),
        },
    )
    trace_path = persona_dir / "exploration-trace.json"
    trace_path.write_text(
        json.dumps(redact_secrets(trace.model_dump(mode="json")), indent=2, default=str),
        encoding="utf-8",
    )
    evidence_refs.append(
        EvidenceRef(
            kind=EvidenceKind.REPORT,
            path=str(trace_path),
            media_type="application/json",
            sha256=compute_file_sha256(trace_path),
            description=f"Captured ExplorationTrace for persona '{persona.name}'",
        )
    )
    return trace, evidence_refs, all_visual_issues


async def _run_mobile_persona_async(
    *,
    persona: PersonaSpec,
    opts: ExploreEngineOptions,
    trace_id: str,
    run_id: str,
    span_id: str,
    persona_dir: Path,
    context: EngineContext,
) -> tuple[ExplorationTrace, list[EvidenceRef]]:
    evidence_refs: list[EvidenceRef] = []
    steps: list[CapturedExplorationStep] = []
    mob_platform: Literal["android", "ios", "auto"]
    if persona.platform == "android":
        mob_platform = "android"
    elif persona.platform == "ios":
        mob_platform = "ios"
    else:
        mob_platform = "auto"

    profile = MobileDeviceProfile(
        name=persona.name,
        platform=mob_platform,
        device_id=persona.device_id,
        viewport_width=persona.viewport_width,
        viewport_height=persona.viewport_height,
    )
    traceparent = format_traceparent(trace_id, span_id)

    assert opts.mobile_ws_url is not None
    rpc_timeout = context.remaining_timeout(15.0)
    effective_rpc_timeout = max(0.1, rpc_timeout) if rpc_timeout is not None else 15.0
    async with MobileCLIRPCClient(
        opts.mobile_ws_url, timeout_seconds=effective_rpc_timeout
    ) as client:
        sess = await client.start_session(profile, traceparent=traceparent)
        session_id = str(sess.get("session_id") or "default")
        try:
            ui_tree = await client.get_ui_tree(session_id)
            tree_path = persona_dir / "mobile-ui-tree.json"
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
                    description=f"Mobile UI tree explored by {persona.name}",
                )
            )

            actions = [MobileActionSpec.model_validate(a) for a in opts.mobile_actions]
            if not actions and isinstance(ui_tree, dict):
                for child in ui_tree.get("children") or []:
                    if isinstance(child, dict) and child.get("label"):
                        actions.append(
                            MobileActionSpec(
                                action="tap",
                                selector=str(child["label"]),
                                selector_type="text",
                            )
                        )
                        if len(actions) >= persona.max_steps:
                            break

            for idx, act in enumerate(actions[: persona.max_steps], start=1):
                context.check_cancelled()
                await client.execute_action(session_id, act, traceparent=traceparent)
                shot_bytes = (
                    await client.capture_screenshot(session_id)
                    if opts.capture_screenshots
                    else None
                )
                shot_path_str: str | None = None
                if shot_bytes is not None:
                    shot_path = persona_dir / f"mob_step_{idx:02d}.png"
                    shot_path.write_bytes(shot_bytes)
                    shot_path_str = str(shot_path)
                    evidence_refs.append(
                        EvidenceRef(
                            kind=EvidenceKind.SCREENSHOT,
                            path=shot_path_str,
                            media_type="image/png",
                            sha256=compute_file_sha256(shot_path),
                            description=f"Mobile step {idx} ({persona.name})",
                        )
                    )
                steps.append(
                    CapturedExplorationStep(
                        step_index=idx,
                        persona=persona.name,
                        url_before=f"mobile://{persona.platform}",
                        url_after=f"mobile://{persona.platform}",
                        action="tap",
                        selector=act.selector or act.action,
                        value=act.value or act.text,
                        screenshot_path=shot_path_str,
                    )
                )
        finally:
            await client.end_session(session_id)

    trace = ExplorationTrace(
        target_url=opts.mobile_ws_url or "mobile://device",
        persona=persona.name,
        device_info=persona.to_device_info(),
        visited_urls=[f"mobile://{persona.platform}"],
        steps=steps,
    )
    trace_path = persona_dir / "exploration-trace.json"
    trace_path.write_text(
        json.dumps(redact_secrets(trace.model_dump(mode="json")), indent=2, default=str),
        encoding="utf-8",
    )
    evidence_refs.append(
        EvidenceRef(
            kind=EvidenceKind.REPORT,
            path=str(trace_path),
            media_type="application/json",
            sha256=compute_file_sha256(trace_path),
            description=f"Captured Mobile ExplorationTrace for {persona.name}",
        )
    )
    return trace, evidence_refs


def run_mobile_persona_exploration(
    *,
    persona: PersonaSpec,
    opts: ExploreEngineOptions,
    trace_id: str,
    run_id: str,
    span_id: str,
    artifacts_root: Path,
    context: EngineContext,
) -> tuple[ExplorationTrace, list[EvidenceRef]]:
    """Run Mobilewright persona exploration under SessionLock exclusivity."""
    lock_resource = f"mobile:{persona.platform}:{persona.device_id or persona.name}"
    lock_ctx = (
        context.session_locks.hold(lock_resource, run_id)
        if context.session_locks is not None
        else nullcontext()
    )
    persona_dir = artifacts_root / _safe_slug(f"{persona.name}_{span_id}")
    persona_dir.mkdir(parents=True, exist_ok=True)
    with lock_ctx:
        return asyncio.run(
            _run_mobile_persona_async(
                persona=persona,
                opts=opts,
                trace_id=trace_id,
                run_id=run_id,
                span_id=span_id,
                persona_dir=persona_dir,
                context=context,
            )
        )


def replay_exploration_trace(
    *,
    trace: ExplorationTrace,
    opts: ExploreEngineOptions,
    trace_id: str,
    run_id: str,
    span_id: str,
    artifacts_root: Path,
    context: EngineContext,
) -> dict[str, Any]:
    """Replay a captured ExplorationTrace, preserving failures & producing HealingProposals."""
    from playwright.sync_api import sync_playwright

    replay_dir = artifacts_root / _safe_slug(f"replay_{trace.exploration_id}_{span_id}")
    replay_dir.mkdir(parents=True, exist_ok=True)
    evidence_refs: list[EvidenceRef] = []
    proposals: list[HealingProposal] = []
    failed_step: dict[str, Any] | None = None
    steps_replayed = 0

    vp_w = int(trace.device_info.get("viewport_width", 1280))
    vp_h = int(trace.device_info.get("viewport_height", 720))

    lock_resource = f"explore:replay:{opts.session_id or trace.exploration_id}"
    lock_ctx = (
        context.session_locks.hold(lock_resource, run_id)
        if context.session_locks is not None
        else nullcontext()
    )

    with lock_ctx:
        pw = sync_playwright().start()
        browser = None
        try:
            launcher = getattr(pw, opts.browser)
            launch_kwargs: dict[str, Any] = {"headless": opts.headless}
            if opts.executable_path:
                launch_kwargs["executable_path"] = opts.executable_path
            if opts.channel:
                launch_kwargs["channel"] = opts.channel
            browser = launcher.launch(**launch_kwargs)
            rem_replay_s = context.remaining_timeout(opts.timeout_ms / 1000.0)
            replay_timeout_ms = (
                max(100, round(rem_replay_s * 1000.0))
                if rem_replay_s is not None
                else opts.timeout_ms
            )
            browser_context = browser.new_context(viewport={"width": vp_w, "height": vp_h})
            browser_context.set_default_timeout(min(replay_timeout_ms, 2500))
            if opts.propagate_traceparent:
                replay_traceparent = format_traceparent(trace_id, span_id)
                replay_tracestate = format_tracestate(run_id)
                replay_origins: set[str] = {
                    origin
                    for item in [
                        opts.base_url,
                        trace.target_url,
                        *opts.trace_propagate_origins,
                    ]
                    if (origin := extract_origin(item)) is not None
                }

                def _replay_route(route: Any, pw_req: Any) -> None:
                    if should_propagate_trace(
                        pw_req.url,
                        replay_origins,
                        opts.trace_propagate_all,
                    ):
                        headers = dict(pw_req.headers)
                        lower_keys = {k.lower() for k in headers}
                        if TRACEPARENT_HEADER not in lower_keys:
                            headers[TRACEPARENT_HEADER] = replay_traceparent
                        if TRACESTATE_HEADER not in lower_keys:
                            headers[TRACESTATE_HEADER] = replay_tracestate
                        route.continue_(headers=headers)
                    else:
                        route.continue_()

                browser_context.route("**/*", _replay_route)
            page = browser_context.new_page()
            page.goto(trace.target_url, wait_until="load", timeout=replay_timeout_ms)

            for step in trace.steps:
                context.check_cancelled()
                try:
                    locator = page.locator(step.selector).first
                    locator.wait_for(state="visible", timeout=2000)
                    if step.action == "fill":
                        locator.fill(step.value or "", timeout=2000)
                    elif step.action in {"click", "tap"}:
                        locator.click(timeout=2000)
                    elif step.action == "goto":
                        page.goto(step.url_after, wait_until="load", timeout=replay_timeout_ms)
                    steps_replayed += 1
                except (TimeoutError, InterruptedError):
                    raise
                except Exception as exc:
                    # Non-silent rule: record original selector failure cleanly AND propose healing.
                    failed_step = {
                        "step_index": step.step_index,
                        "selector": step.selector,
                        "action": step.action,
                        "error": str(exc),
                    }
                    candidates = extract_dom_candidates(page)
                    proposal = propose_non_silent_healing(
                        broken_step=step,
                        candidates=candidates,
                        target_test=f"exploration_{trace.exploration_id}",
                    )
                    if proposal is not None:
                        proposals.append(proposal)
                    break

            if opts.capture_screenshots:
                shot = replay_dir / "replay-final.png"
                page.screenshot(path=str(shot), full_page=True)
                evidence_refs.append(
                    EvidenceRef(
                        kind=EvidenceKind.SCREENSHOT,
                        path=str(shot),
                        media_type="image/png",
                        sha256=compute_file_sha256(shot),
                        description="Final replay state",
                    )
                )
            browser_context.close()
        finally:
            if browser is not None:
                browser.close()
            pw.stop()

    report = {
        "exploration_id": trace.exploration_id,
        "status": "failed" if failed_step is not None else "passed",
        "original_failure_preserved": True,
        "steps_replayed": steps_replayed,
        "total_steps": len(trace.steps),
        "failed_step": failed_step,
        "healing_proposals": [p.model_dump(mode="json") for p in proposals],
    }
    report_path = replay_dir / "replay-report.json"
    report_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    evidence_refs.append(
        EvidenceRef(
            kind=EvidenceKind.REPORT,
            path=str(report_path),
            media_type="application/json",
            sha256=compute_file_sha256(report_path),
            description="Exploration replay report and non-silent healing proposals",
        )
    )
    report["evidence"] = evidence_refs
    return report
