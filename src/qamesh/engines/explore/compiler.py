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


def compile_trace_to_pytest(trace: ExplorationTrace, *, test_name: str | None = None) -> str:
    """Compile a captured ExplorationTrace into a reviewable pytest Playwright draft."""
    fn_name = _safe_identifier(test_name or f"test_explored_{trace.persona}")
    if not fn_name.startswith("test_"):
        fn_name = f"test_{fn_name}"

    lines = [
        '"""AUTO-GENERATED QAMesh Exploration Draft (requires review & AUTHOR approval)."""',
        "",
        "from playwright.sync_api import Page, expect",
        "",
        "",
        f"def {fn_name}(qamesh_page: Page) -> None:",
        f"    # Source exploration_id={trace.exploration_id} persona={trace.persona}",
        f"    qamesh_page.goto({json.dumps(trace.target_url)}, wait_until='load')",
    ]

    for step in trace.steps:
        if step.action == "goto":
            lines.append(f"    qamesh_page.goto({json.dumps(step.url_after)}, wait_until='load')")
        elif step.action == "fill":
            val = step.value or ""
            lines.append(
                f"    qamesh_page.locator({json.dumps(step.selector)}).fill({json.dumps(val)})"
            )
        elif step.action in {"click", "tap"}:
            lines.append(f"    qamesh_page.locator({json.dumps(step.selector)}).click()")
        elif step.action == "press":
            press_val = json.dumps(step.value or "Enter")
            lines.append(f"    qamesh_page.locator({json.dumps(step.selector)}).press({press_val})")
        if step.fallback_selectors:
            alts = ", ".join(step.fallback_selectors[:3])
            lines.append(f"    # fallback selectors: {alts}")

    if trace.visited_urls:
        lines.append(f"    expect(qamesh_page).to_have_url({json.dumps(trace.visited_urls[-1])})")
    lines.append("")
    return "\n".join(lines)


def compile_trace_to_yaml(trace: ExplorationTrace, *, scenario_name: str | None = None) -> str:
    """Compile a captured ExplorationTrace into a QAMesh Playwright YAML scenario draft."""
    actions: list[dict[str, object]] = [{"action": "goto", "url": trace.target_url}]
    for step in trace.steps:
        if step.action == "fill":
            actions.append({"action": "fill", "selector": step.selector, "value": step.value or ""})
        elif step.action in {"click", "tap"}:
            actions.append({"action": "click", "selector": step.selector})
        elif step.action == "goto":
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
    header = f"# AUTO-GENERATED QAMesh Exploration Draft (exploration_id={trace.exploration_id})\n"
    return header + yaml.safe_dump({"scenarios": [payload]}, sort_keys=False)
