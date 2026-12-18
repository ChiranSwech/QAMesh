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
from qamesh.core.contracts.ai import (
    LLMCompletionRequest,
    ModelProviderAdapter,
    VisionAnalysisRequest,
    VisionAnalyzer,
)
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


_GOAL_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "into",
        "that",
        "this",
        "from",
        "all",
        "page",
        "verify",
        "test",
        "discover",
        "check",
        "interactive",
        "workflows",
        "visual",
        "layout",
        "integrity",
    }
)


def _goal_tokens(goal: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", goal.lower())
        if len(tok) >= 3 and tok not in _GOAL_STOPWORDS
    }


def _goal_relevance_score(cand: DOMCandidate, goal_tokens: set[str]) -> float:
    if not goal_tokens:
        return 0.0
    haystack = " ".join(
        [
            cand.text,
            cand.aria_label,
            cand.data_testid,
            cand.element_id,
            cand.name_attr,
            cand.href,
            cand.input_type,
        ]
    ).lower()
    cand_tokens = set(re.findall(r"[a-z0-9]+", haystack))
    matches = len(goal_tokens & cand_tokens)
    return float(matches) / float(len(goal_tokens))


def _is_submit_candidate(cand: DOMCandidate) -> bool:
    if cand.input_type.lower() == "submit":
        return True
    label = f"{cand.text} {cand.aria_label} {cand.element_id} {cand.data_testid}".lower()
    return any(word in label for word in ("submit", "save", "send", "continue", "login", "sign"))


def _select_fill_value(cand: DOMCandidate, persona: PersonaSpec, step_num: int) -> str:
    seeded = (
        persona.seed_inputs.get(cand.element_id)
        or persona.seed_inputs.get(cand.name_attr)
        or persona.seed_inputs.get(cand.data_testid)
    )
    if seeded:
        return seeded

    if persona.strategy == "form_fuzz":
        itype = cand.input_type.lower()
        if itype == "email":
            return "fuzz+test'@invalid.example"
        if itype in {"number", "range"}:
            return "-999999"
        if itype == "url":
            return "https://fuzz.invalid/%00probe"
        if itype == "password":
            return "Fuzz!P@ss<script>999"
        if itype == "tel":
            return "+000-000-0000"
        field_tag = cand.name_attr or cand.element_id or cand.tag
        return f"fuzz_{field_tag}_'\"<>_{step_num}"

    return persona.seed_inputs.get("default") or f"{persona.name}_input"


def _candidate_pool(
    candidates: list[DOMCandidate],
    interacted_selectors: set[str],
    filled_selectors: set[str],
    strategy: str,
    goal: str = "",
) -> list[tuple[str, DOMCandidate, str | None]]:
    goal_tokens = _goal_tokens(goal)
    unfilled_inputs = [
        cand
        for cand in candidates
        if cand.tag in {"input", "textarea"} and cand.selector not in filled_selectors
    ]
    unselected_selects = [
        cand
        for cand in candidates
        if cand.tag == "select" and cand.selector not in filled_selectors
    ]
    clickable = [
        cand
        for cand in candidates
        if (cand.tag in {"button", "a"} or cand.role in {"button", "link"})
        and cand.selector not in interacted_selectors
    ]

    if strategy == "form_fuzz":
        unfilled_inputs.sort(
            key=lambda c: (
                -_goal_relevance_score(c, goal_tokens),
                0 if c.input_type in {"email", "password", "number", "url", "text"} else 1,
                c.selector,
            )
        )
        unselected_selects.sort(key=lambda c: (-_goal_relevance_score(c, goal_tokens), c.selector))
        clickable.sort(
            key=lambda c: (
                0 if _is_submit_candidate(c) else 1,
                -_goal_relevance_score(c, goal_tokens),
                0 if not c.href else 1,
                c.selector,
            )
        )
        out_fuzz: list[tuple[str, DOMCandidate, str | None]] = [
            ("fill", c, c.selector) for c in unfilled_inputs
        ]
        out_fuzz.extend(("select", c, c.selector) for c in unselected_selects)
        out_fuzz.extend(("click", c, None) for c in clickable)
        return out_fuzz

    if strategy == "breadth_first":
        clickable.sort(
            key=lambda c: (
                0 if c.href else 1,
                -_goal_relevance_score(c, goal_tokens),
                c.selector,
            )
        )
        unfilled_inputs.sort(key=lambda c: (-_goal_relevance_score(c, goal_tokens), c.selector))
        unselected_selects.sort(key=lambda c: (-_goal_relevance_score(c, goal_tokens), c.selector))
        nav_links = [c for c in clickable if c.href]
        buttons = [c for c in clickable if not c.href]
        out_bfs: list[tuple[str, DOMCandidate, str | None]] = [
            ("click", c, None) for c in nav_links
        ]
        out_bfs.extend(("fill", c, c.selector) for c in unfilled_inputs)
        out_bfs.extend(("select", c, c.selector) for c in unselected_selects)
        out_bfs.extend(("click", c, None) for c in buttons)
        return out_bfs

    unfilled_inputs.sort(key=lambda c: (-_goal_relevance_score(c, goal_tokens), c.selector))
    unselected_selects.sort(key=lambda c: (-_goal_relevance_score(c, goal_tokens), c.selector))
    clickable.sort(
        key=lambda c: (
            -_goal_relevance_score(c, goal_tokens),
            0 if not c.href else 1,
            c.selector,
        )
    )
    best_input_goal = max(
        (_goal_relevance_score(c, goal_tokens) for c in [*unfilled_inputs, *unselected_selects]),
        default=-1.0,
    )
    best_click_goal = (
        max(_goal_relevance_score(c, goal_tokens) for c in clickable) if clickable else -1.0
    )
    if goal_tokens and best_click_goal > best_input_goal:
        out_goal: list[tuple[str, DOMCandidate, str | None]] = [
            ("click", c, None) for c in clickable
        ]
        out_goal.extend(("fill", c, c.selector) for c in unfilled_inputs)
        out_goal.extend(("select", c, c.selector) for c in unselected_selects)
        return out_goal
    out_default: list[tuple[str, DOMCandidate, str | None]] = [
        ("fill", c, c.selector) for c in unfilled_inputs
    ]
    out_default.extend(("select", c, c.selector) for c in unselected_selects)
    out_default.extend(("click", c, None) for c in clickable)
    return out_default


def _pick_next_candidate(
    candidates: list[DOMCandidate],
    interacted_selectors: set[str],
    filled_selectors: set[str],
    strategy: str,
    goal: str = "",
) -> tuple[str, DOMCandidate, str | None] | None:
    pool = _candidate_pool(candidates, interacted_selectors, filled_selectors, strategy, goal)
    return pool[0] if pool else None


def _llm_choose_candidate(
    pool: list[tuple[str, DOMCandidate, str | None]],
    persona: PersonaSpec,
    current_url: str,
    llm_provider: ModelProviderAdapter,
    llm_opts: dict[str, Any],
    *,
    timeout_seconds: float | None = None,
) -> tuple[str, DOMCandidate, str | None] | None:
    if not pool:
        return None
    listing = "\n".join(
        f"{idx}: {kind} {cand.selector} (tag={cand.tag}, text={cand.text or cand.aria_label!r})"
        for idx, (kind, cand, _) in enumerate(pool[:20])
    )
    model_hint = llm_opts.get("model") if isinstance(llm_opts.get("model"), str) else None
    resp = llm_provider.complete(
        LLMCompletionRequest(
            prompt=(
                f"Persona: {persona.name} (goal: {persona.goal})\n"
                f"Current URL: {current_url}\n"
                f"Available actions:\n{listing}\n\n"
                'Pick the best next action index and respond with JSON: {"index": <int>}'
            ),
            system_prompt="You are a QA exploration planner. Return strict JSON with key 'index'.",
            model=model_hint,
            json_mode=True,
            timeout_seconds=timeout_seconds,
        ),
        config=llm_opts,
    )
    cleaned = resp.text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and isinstance(parsed.get("index"), int):
            idx = int(parsed["index"])
            if 0 <= idx < min(len(pool), 20):
                return pool[idx]
    except Exception:
        return None
    return None


def _run_vision_check(
    *,
    vision_provider: VisionAnalyzer,
    vision_opts: dict[str, Any],
    image_path: Path,
    url: str,
    persona: PersonaSpec,
    timeout_seconds: float | None = None,
) -> list[dict[str, Any]]:
    model_hint = vision_opts.get("model") if isinstance(vision_opts.get("model"), str) else None
    v_resp = vision_provider.analyze_screenshot(
        VisionAnalysisRequest(
            image_path=str(image_path),
            url=url,
            prompt=(
                f"Inspect screenshot at {url} for visual bugs, clipping, contrast, "
                f"or broken layout for persona '{persona.name}' (goal: {persona.goal})."
            ),
            model=model_hint,
            timeout_seconds=timeout_seconds,
        ),
        config=vision_opts,
    )
    return [
        {
            "check": finding.check,
            "severity": finding.severity,
            "element": finding.element,
            "message": finding.message,
            "confidence": finding.confidence,
            "source": f"vision:{v_resp.provider_name}",
            "model": v_resp.model,
        }
        for finding in v_resp.issues
    ]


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

    llm_provider: ModelProviderAdapter | None = None
    llm_opts: dict[str, Any] = {}
    if opts.ai_goal_planning or opts.ai_provider is not None:
        resolved_llm = context.resolve_ai_provider(opts.ai_provider, kind="llm")
        if resolved_llm is None or not isinstance(resolved_llm[0], ModelProviderAdapter):
            raise RuntimeError(
                "AI goal planning requested, but no enabled ModelProviderAdapter "
                f"({opts.ai_provider or 'any'}) is registered."
            )
        llm_candidate, llm_opts = resolved_llm
        if not isinstance(llm_candidate, ModelProviderAdapter):
            raise RuntimeError("Resolved AI provider does not implement ModelProviderAdapter.")
        llm_provider = llm_candidate

    vision_provider: VisionAnalyzer | None = None
    vision_opts: dict[str, Any] = {}
    if opts.use_vision_qa or opts.vision_provider is not None:
        resolved_vision = context.resolve_ai_provider(opts.vision_provider, kind="vision")
        if resolved_vision is None or not isinstance(resolved_vision[0], VisionAnalyzer):
            raise RuntimeError(
                "Vision QA requested, but no enabled VisionAnalyzer "
                f"({opts.vision_provider or 'any'}) is registered."
            )
        vision_candidate, vision_opts = resolved_vision
        if not isinstance(vision_candidate, VisionAnalyzer):
            raise RuntimeError("Resolved Vision provider does not implement VisionAnalyzer.")
        vision_provider = vision_candidate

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

            if opts.capture_screenshots or opts.run_visual_qa or vision_provider is not None:
                need_shot_bytes = (
                    opts.capture_screenshots
                    or bool(opts.baseline_screenshot_path)
                    or vision_provider is not None
                )
                init_bytes = page.screenshot(full_page=True) if need_shot_bytes else None
                shot0 = persona_dir / "step_00_initial.png"
                if init_bytes is not None and (
                    opts.capture_screenshots or vision_provider is not None
                ):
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
                if opts.run_visual_qa:
                    baseline = (
                        Path(opts.baseline_screenshot_path)
                        if opts.baseline_screenshot_path
                        else None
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
                    shot_meta = qa0.get("screenshot_analysis")
                    if (
                        isinstance(shot_meta, dict)
                        and shot_meta.get("diff_path")
                        and (
                            shot_meta.get("exceeds_threshold")
                            or shot_meta.get("dimension_mismatch")
                        )
                    ):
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
                if vision_provider is not None and shot0.is_file():
                    rem_v0 = context.remaining_timeout()
                    all_visual_issues.extend(
                        _run_vision_check(
                            vision_provider=vision_provider,
                            vision_opts=vision_opts,
                            image_path=shot0,
                            url=page.url,
                            persona=persona,
                            timeout_seconds=max(0.001, rem_v0) if rem_v0 is not None else None,
                        )
                    )

            for step_num in range(1, persona.max_steps + 1):
                context.check_cancelled()
                step_rem = context.remaining_timeout(opts.timeout_ms / 1000.0)
                if step_rem is not None and step_rem <= 0.0:
                    raise TimeoutError("Exploration exceeded remaining run deadline")
                step_timeout_ms = (
                    max(100, round(step_rem * 1000.0)) if step_rem is not None else opts.timeout_ms
                )
                candidates = extract_dom_candidates(page)
                pool = _candidate_pool(
                    candidates,
                    interacted,
                    filled,
                    persona.strategy,
                    persona.goal,
                )
                choice: tuple[str, DOMCandidate, str | None] | None = None
                if llm_provider is not None and pool:
                    rem_llm = context.remaining_timeout()
                    choice = _llm_choose_candidate(
                        pool,
                        persona,
                        page.url,
                        llm_provider,
                        llm_opts,
                        timeout_seconds=max(0.001, rem_llm) if rem_llm is not None else None,
                    )
                if choice is None:
                    choice = pool[0] if pool else None
                if choice is None:
                    break

                act_kind, cand, _ = choice
                url_before = page.url
                step_errors_before = len(console_errors)

                fill_val: str | None = None
                if act_kind == "fill":
                    filled.add(cand.selector)
                    fill_val = _select_fill_value(cand, persona, step_num)
                    try:
                        page.locator(cand.selector).first.fill(fill_val, timeout=step_timeout_ms)
                    except Exception as step_exc:
                        if context.cancel_event.is_set() or (
                            (rem_check := context.remaining_timeout()) is not None
                            and rem_check <= 0.0
                        ):
                            context.check_cancelled()
                            raise TimeoutError(str(step_exc)) from step_exc
                        console_errors.append(f"[explore_step_error] {step_exc}")
                        continue
                elif act_kind == "select":
                    filled.add(cand.selector)
                    fill_val = _select_fill_value(cand, persona, step_num)
                    try:
                        loc = page.locator(cand.selector).first
                        opt_vals = loc.evaluate(
                            "el => Array.from(el.options || []).map(o => o.value)"
                        )
                        if isinstance(opt_vals, list) and opt_vals:
                            if fill_val not in opt_vals:
                                non_empty = [str(v) for v in opt_vals if str(v)]
                                fill_val = non_empty[0] if non_empty else str(opt_vals[0])
                            loc.select_option(fill_val, timeout=step_timeout_ms)
                    except Exception as step_exc:
                        if context.cancel_event.is_set() or (
                            (rem_check := context.remaining_timeout()) is not None
                            and rem_check <= 0.0
                        ):
                            context.check_cancelled()
                            raise TimeoutError(str(step_exc)) from step_exc
                        console_errors.append(f"[explore_step_error] {step_exc}")
                        continue
                else:
                    interacted.add(cand.selector)
                    if cand.href:
                        lower_href = cand.href.strip().lower()
                        if lower_href.startswith(("javascript:", "mailto:", "tel:", "sms:")):
                            continue
                        resolved_href = urllib.parse.urljoin(url_before, cand.href)
                        parsed_href = urllib.parse.urlparse(resolved_href)
                        if parsed_href.scheme in {"http", "https"} and not _same_origin(
                            start_url, resolved_href
                        ):
                            continue
                    try:
                        page.locator(cand.selector).first.click(timeout=step_timeout_ms)
                        with suppress(Exception):
                            page.wait_for_timeout(120)
                            page.wait_for_load_state("domcontentloaded", timeout=2000)
                            page.wait_for_load_state("networkidle", timeout=1500)
                    except Exception as step_exc:
                        if context.cancel_event.is_set() or (
                            (rem_check := context.remaining_timeout()) is not None
                            and rem_check <= 0.0
                        ):
                            context.check_cancelled()
                            raise TimeoutError(str(step_exc)) from step_exc
                        console_errors.append(f"[explore_step_error] {step_exc}")
                        continue

                url_after = page.url
                if url_after not in visited_urls:
                    visited_urls.append(url_after)

                shot_path_str: str | None = None
                step_shot_bytes: bytes | None = None
                step_shot_file: Path | None = None
                if opts.capture_screenshots or vision_provider is not None:
                    raw_shot = page.screenshot(full_page=True)
                    step_shot_bytes = bytes(raw_shot)
                    step_shot_file = (
                        persona_dir / f"step_{step_num:02d}_{_safe_slug(cand.selector)}.png"
                    )
                    step_shot_file.write_bytes(step_shot_bytes)
                    shot_path_str = str(step_shot_file)
                    evidence_refs.append(
                        EvidenceRef(
                            kind=EvidenceKind.SCREENSHOT,
                            path=shot_path_str,
                            media_type="image/png",
                            sha256=compute_file_sha256(step_shot_file),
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
                            ignore_selectors=opts.ignore_selectors,
                            ignore_regions=opts.ignore_regions,
                        )
                    except Exception:
                        with suppress(Exception):
                            page.wait_for_load_state("domcontentloaded", timeout=2000)
                        qa_res = analyze_page_visual_qa(
                            page,
                            screenshot_bytes=step_shot_bytes,
                            rtl=persona.rtl,
                            min_touch_target_px=44 if persona.is_mobile else 24,
                            ignore_selectors=opts.ignore_selectors,
                            ignore_regions=opts.ignore_regions,
                        )
                    step_visual_issues = list(qa_res["issues"])
                    all_visual_issues.extend(step_visual_issues)
                if vision_provider is not None and step_shot_file is not None:
                    rem_vi = context.remaining_timeout()
                    vision_issues = _run_vision_check(
                        vision_provider=vision_provider,
                        vision_opts=vision_opts,
                        image_path=step_shot_file,
                        url=url_after,
                        persona=persona,
                        timeout_seconds=max(0.001, rem_vi) if rem_vi is not None else None,
                    )
                    step_visual_issues.extend(vision_issues)
                    all_visual_issues.extend(vision_issues)

                step_action_name: Literal["fill", "select", "click"] = (
                    "fill"
                    if act_kind == "fill"
                    else ("select" if act_kind == "select" else "click")
                )
                steps.append(
                    CapturedExplorationStep(
                        step_index=step_num,
                        persona=persona.name,
                        url_before=url_before,
                        url_after=url_after,
                        action=step_action_name,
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

    if llm_provider is not None and vision_provider is not None:
        execution_mode = "vision_and_llm_assisted"
    elif llm_provider is not None:
        execution_mode = "llm_assisted"
    elif vision_provider is not None:
        execution_mode = "vision_assisted"
    else:
        execution_mode = "deterministic_dom"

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
            "execution_mode": execution_mode,
            "strategy": persona.strategy,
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
    traceparent = format_traceparent(trace_id, span_id) if opts.propagate_traceparent else None
    tracestate = format_tracestate(run_id) if opts.propagate_traceparent else None

    assert opts.mobile_ws_url is not None
    rpc_timeout = context.remaining_timeout(15.0)
    effective_rpc_timeout = max(0.1, rpc_timeout) if rpc_timeout is not None else 15.0
    async with MobileCLIRPCClient(
        opts.mobile_ws_url, timeout_seconds=effective_rpc_timeout
    ) as client:
        sess = await client.start_session(profile, traceparent=traceparent, tracestate=tracestate)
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
                if act.action != "screenshot":
                    await client.execute_action(
                        session_id,
                        act,
                        traceparent=traceparent,
                        tracestate=tracestate,
                    )
                shot_bytes = (
                    await client.capture_screenshot(session_id)
                    if (opts.capture_screenshots or act.action == "screenshot")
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
                        action=act.action,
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
        summary={
            "steps_captured": len(steps),
            "execution_mode": "mobile_rpc",
            "strategy": persona.strategy,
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
    failed_steps: list[dict[str, Any]] = []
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
            browser_context = browser.new_context(
                viewport={"width": vp_w, "height": vp_h},
                is_mobile=bool(trace.device_info.get("is_mobile", False)),
                has_touch=bool(trace.device_info.get("has_touch", False)),
            )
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
                    if step.action in {"goto", "open_url"}:
                        page.goto(step.url_after, wait_until="load", timeout=replay_timeout_ms)
                        steps_replayed += 1
                        continue
                    locator = page.locator(step.selector).first
                    locator.wait_for(state="visible", timeout=2000)
                    if step.action in {"fill", "type_text"}:
                        locator.fill(step.value or "", timeout=2000)
                    elif step.action == "select":
                        locator.select_option(step.value or "", timeout=2000)
                    elif step.action in {"click", "tap"}:
                        locator.click(timeout=2000)
                    elif step.action in {"press", "press_key"}:
                        locator.press(step.value or "Enter", timeout=2000)
                    steps_replayed += 1
                except (TimeoutError, InterruptedError):
                    raise
                except Exception as exc:
                    rem_left = context.remaining_timeout()
                    if context.cancel_event.is_set() or (rem_left is not None and rem_left <= 0.0):
                        context.check_cancelled()
                        raise TimeoutError(str(exc)) from exc
                    # Non-silent rule: record original selector failure cleanly AND propose healing.
                    failure_info = {
                        "step_index": step.step_index,
                        "selector": step.selector,
                        "action": step.action,
                        "error": str(exc),
                    }
                    failed_steps.append(failure_info)
                    if failed_step is None:
                        failed_step = failure_info
                    candidates = extract_dom_candidates(page)
                    proposal = propose_non_silent_healing(
                        broken_step=step,
                        candidates=candidates,
                        target_test=f"exploration_{trace.exploration_id}",
                    )
                    if proposal is not None:
                        proposals.append(proposal)
                    if not opts.continue_on_error:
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

    proposals_path: Path | None = None
    if proposals:
        proposals_path = replay_dir / "healing-proposals.json"
        proposals_path.write_text(
            json.dumps(
                redact_secrets(
                    {
                        "exploration_id": trace.exploration_id,
                        "original_failure_preserved": True,
                        "healing_proposals": [p.model_dump(mode="json") for p in proposals],
                    }
                ),
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        evidence_refs.append(
            EvidenceRef(
                kind=EvidenceKind.REPORT,
                path=str(proposals_path),
                media_type="application/json",
                sha256=compute_file_sha256(proposals_path),
                description="Pending non-silent HealingProposal bundle",
            )
        )

    report = {
        "exploration_id": trace.exploration_id,
        "status": "failed" if failed_step is not None else "passed",
        "original_failure_preserved": True,
        "execution_mode": "deterministic_replay",
        "steps_replayed": steps_replayed,
        "total_steps": len(trace.steps),
        "failed_step": failed_step,
        "failed_steps": failed_steps,
        "healing_proposals": [p.model_dump(mode="json") for p in proposals],
        "healing_proposals_path": str(proposals_path) if proposals_path is not None else None,
    }
    report_path = replay_dir / "replay-report.json"
    report_path.write_text(
        json.dumps(redact_secrets(report), indent=2, default=str),
        encoding="utf-8",
    )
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
