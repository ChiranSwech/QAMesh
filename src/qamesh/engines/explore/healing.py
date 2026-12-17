"""DOM candidate extractor and transparent, non-silent self-healing analyzer."""

from __future__ import annotations

import difflib
import math
from typing import Any

from qamesh.engines.explore.models import (
    CapturedExplorationStep,
    DOMCandidate,
    HealingProposal,
)

DOM_CANDIDATES_JS = r"""
() => {
  const selectors =
    'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"], [role="link"]';
  const items = [];
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;

  function cssEscape(val) {
    if (window.CSS && typeof window.CSS.escape === "function") return window.CSS.escape(val);
    return val.replace(/["\\]/g, "\\$&");
  }

  for (const el of document.querySelectorAll(selectors)) {
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden") continue;
    const rect = el.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) continue;

    const tag = el.tagName.toLowerCase();
    const elId = (el.getAttribute("id") || "").trim();
    const testId = (el.getAttribute("data-testid") || el.getAttribute("data-test") || "").trim();
    const aria = (el.getAttribute("aria-label") || "").trim();
    const nameAttr = (el.getAttribute("name") || "").trim();
    const text = (el.innerText || el.textContent || el.value || "").trim().slice(0, 80);
    const href = (el.getAttribute("href") || "").trim();
    const role = (el.getAttribute("role") || "").trim();
    const inputType = (el.getAttribute("type") || "").trim();

    const fallbacks = [];
    if (testId) fallbacks.push(`[data-testid="${cssEscape(testId)}"]`);
    if (elId) fallbacks.push(`#${cssEscape(elId)}`);
    if (aria) fallbacks.push(`[aria-label="${cssEscape(aria)}"]`);
    if (nameAttr) fallbacks.push(`${tag}[name="${cssEscape(nameAttr)}"]`);
    if (text && (tag === "button" || tag === "a" || role === "button")) {
      fallbacks.push(`${tag}:has-text("${text.replace(/"/g, '\\"')}")`);
    }

    const primary = fallbacks[0] || `${tag}`;
    items.push({
      selector: primary,
      fallback_selectors: fallbacks,
      tag,
      role,
      text,
      aria_label: aria,
      data_testid: testId,
      element_id: elId,
      name_attr: nameAttr,
      href,
      input_type: inputType,
      bbox: {
        left: Math.round(rect.left),
        top: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height),
        vw,
        vh,
      },
    });
  }
  return items;
}
"""


def extract_dom_candidates(page: Any) -> list[DOMCandidate]:
    """Inspect active Playwright Page DOM and return ranked interactive candidates."""
    raw = page.evaluate(DOM_CANDIDATES_JS)
    if not isinstance(raw, list):
        return []
    candidates: list[DOMCandidate] = []
    for item in raw:
        if isinstance(item, dict):
            candidates.append(DOMCandidate.model_validate(item))
    return candidates


def _bbox_proximity_score(
    orig_bbox: dict[str, float] | None,
    cand_bbox: dict[str, float],
) -> float:
    if not orig_bbox or not cand_bbox:
        return 0.0
    dx = float(orig_bbox.get("left", 0.0)) - float(cand_bbox.get("left", 0.0))
    dy = float(orig_bbox.get("top", 0.0)) - float(cand_bbox.get("top", 0.0))
    dist = math.hypot(dx, dy)
    return max(0.0, 1.0 - min(dist / 600.0, 1.0))


def _selector_strategy(selector: str) -> str:
    if selector.startswith("[data-testid"):
        return "data_testid"
    if selector.startswith("#"):
        return "id"
    if selector.startswith("[aria-label"):
        return "aria_label"
    if ":has-text(" in selector:
        return "text_match"
    return "dom_similarity"


def propose_non_silent_healing(
    *,
    broken_step: CapturedExplorationStep,
    candidates: list[DOMCandidate],
    target_test: str,
    min_confidence: float = 0.35,
) -> HealingProposal | None:
    """Rank live DOM replacements for a failed selector without mutating or hiding failure."""
    if not candidates:
        return None

    best_score = -1.0
    best_cand: DOMCandidate | None = None
    best_selector: str | None = None
    best_reasons: list[str] = []

    orig_text = (broken_step.element_text or "").strip().lower()
    orig_tag = (broken_step.element_tag or "").strip().lower()
    orig_fallbacks = set(broken_step.fallback_selectors)

    for cand in candidates:
        if cand.selector == broken_step.selector and all(
            f == broken_step.selector for f in cand.fallback_selectors
        ):
            continue

        score = 0.0
        reasons: list[str] = []

        # 1. Exact backup selector match recorded during exploration
        matching_fallback = next(
            (
                fb
                for fb in cand.fallback_selectors
                if fb in orig_fallbacks and fb != broken_step.selector
            ),
            None,
        )
        if matching_fallback is not None:
            score += 0.55
            reasons.append(f"matched backup selector {matching_fallback}")

        # 2. Visible text / aria-label similarity
        cand_label = (cand.text or cand.aria_label).strip().lower()
        if orig_text and cand_label:
            ratio = difflib.SequenceMatcher(None, orig_text, cand_label).ratio()
            score += 0.45 * ratio
            if ratio >= 0.6:
                reasons.append(f"text similarity {ratio:.2f} ('{cand.text or cand.aria_label}')")

        # 3. Same HTML element tag / semantic role
        if orig_tag and cand.tag == orig_tag:
            score += 0.15
            reasons.append(f"matching tag <{cand.tag}>")

        # 4. Spatial bounding-box proximity
        prox = _bbox_proximity_score(broken_step.bbox, cand.bbox)
        score += 0.15 * prox
        if prox >= 0.5:
            reasons.append(f"layout proximity {prox:.2f}")

        capped = min(0.99, round(score, 3))
        chosen = matching_fallback or cand.selector
        if capped > best_score and chosen != broken_step.selector:
            best_score = capped
            best_cand = cand
            best_selector = chosen
            best_reasons = reasons

    if best_cand is None or best_selector is None or best_score < min_confidence:
        return None

    diff = "\n".join(
        [
            f"--- a/{target_test}",
            f"+++ b/{target_test}",
            f"@@ step {broken_step.step_index} ({broken_step.action}) @@",
            f"- selector: {broken_step.selector!r}",
            f"+ selector: {best_selector!r}  # confidence={best_score:.2f} [PENDING APPROVAL]",
        ]
    )

    return HealingProposal(
        target_step_index=broken_step.step_index,
        target_test=target_test,
        original_selector=broken_step.selector,
        proposed_selector=best_selector,
        confidence=best_score,
        strategy=_selector_strategy(best_selector),
        rationale="; ".join(best_reasons) or "Matched structural DOM candidate",
        original_failure_preserved=True,
        status="pending_approval",
        patch_diff=diff,
    )
