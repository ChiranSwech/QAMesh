"""Deterministic draft test compiler (Compile stage of Explore -> Capture -> Compile)."""

from __future__ import annotations

import json
import re

import yaml

from qamesh.engines.explore.models import ExplorationTrace


def _safe_identifier(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", raw).strip("_").lower()
    if not cleaned:
        return "explored_flow"
    if cleaned[0].isdigit():
        return f"flow_{cleaned}"
    return cleaned


def _safe_comment(text: str) -> str:
    return re.sub(r"[\r\n]+", " ", text).strip()


def compile_trace_to_pytest(trace: ExplorationTrace, *, test_name: str | None = None) -> str:
    """Compile a captured ExplorationTrace into a reviewable pytest Playwright draft."""
    fn_name = _safe_identifier(test_name or f"test_explored_{trace.persona}")
    if not fn_name.startswith("test_"):
        fn_name = f"test_{fn_name}"

    is_mobile_trace = str(trace.target_url).startswith("mobile://") or (
        trace.device_info.get("platform") in {"android", "ios"}
        and not str(trace.target_url).startswith(("http://", "https://"))
    )

    exp_id = _safe_comment(trace.exploration_id)
    persona_lbl = _safe_comment(trace.persona)
    lines = [
        '"""AUTO-GENERATED QAMesh Exploration Draft (requires review & AUTHOR approval)."""',
        "",
        "from playwright.sync_api import Page, expect",
        "",
        "",
        f"def {fn_name}(qamesh_page: Page) -> None:",
        f"    # Source exploration_id={exp_id} persona={persona_lbl}",
    ]
    if is_mobile_trace:
        lines.append(
            f"    # Mobile trace origin: {_safe_comment(trace.target_url)} "
            "(replace selectors/actions with Mobilewright driver steps before enabling)"
        )
    else:
        lines.append(f"    qamesh_page.goto({json.dumps(trace.target_url)}, wait_until='load')")

    for step in trace.steps:
        if step.action == "goto" or step.action == "open_url":
            lines.append(f"    qamesh_page.goto({json.dumps(step.url_after)}, wait_until='load')")
        elif step.action in {"fill", "type_text"}:
            val = step.value or ""
            loc_expr = f"qamesh_page.locator({json.dumps(step.selector)}).first"
            lines.append(f"    {loc_expr}.fill({json.dumps(val)})")
        elif step.action == "select":
            val = step.value or ""
            loc_expr = f"qamesh_page.locator({json.dumps(step.selector)}).first"
            lines.append(f"    {loc_expr}.select_option({json.dumps(val)})")
        elif step.action in {"click", "tap"}:
            lines.append(f"    qamesh_page.locator({json.dumps(step.selector)}).first.click()")
        elif step.action in {"press", "press_key"}:
            press_val = json.dumps(step.value or "Enter")
            lines.append(
                f"    qamesh_page.locator({json.dumps(step.selector)}).first.press({press_val})"
            )
        if step.fallback_selectors:
            alts = _safe_comment(", ".join(step.fallback_selectors[:3]))
            lines.append(f"    # fallback selectors: {alts}")

    if trace.visited_urls and not is_mobile_trace:
        last_url = str(trace.visited_urls[-1])
        if last_url.startswith(("http://", "https://")):
            lines.append(f"    expect(qamesh_page).to_have_url({json.dumps(last_url)})")
    lines.append("")
    return "\n".join(lines)


def compile_trace_to_yaml(trace: ExplorationTrace, *, scenario_name: str | None = None) -> str:
    """Compile a captured ExplorationTrace into a QAMesh Playwright YAML scenario draft."""
    actions: list[dict[str, object]] = [{"action": "goto", "url": trace.target_url}]
    for step in trace.steps:
        if step.action in {"fill", "type_text"}:
            actions.append({"action": "fill", "selector": step.selector, "value": step.value or ""})
        elif step.action == "select":
            actions.append(
                {"action": "select", "selector": step.selector, "value": step.value or ""}
            )
        elif step.action in {"click", "tap"}:
            actions.append({"action": "click", "selector": step.selector})
        elif step.action in {"press", "press_key"}:
            actions.append(
                {"action": "press", "selector": step.selector, "key": step.value or "Enter"}
            )
        elif step.action in {"goto", "open_url"}:
            actions.append({"action": "goto", "url": step.url_after})

    payload = {
        "name": scenario_name or f"explored_{trace.persona}",
        "tags": ["compiled-draft", trace.persona],
        "viewport": {
            "width": int(trace.device_info.get("viewport_width", 1280)),
            "height": int(trace.device_info.get("viewport_height", 720)),
        },
        "actions": actions,
    }
    header = (
        f"# AUTO-GENERATED QAMesh Exploration Draft "
        f"(exploration_id={_safe_comment(trace.exploration_id)})\n"
    )
    return header + yaml.safe_dump({"scenarios": [payload]}, sort_keys=False)
