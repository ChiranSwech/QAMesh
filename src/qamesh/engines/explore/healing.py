"""DOM candidate extractor and transparent, non-silent self-healing analyzer."""

from __future__ import annotations

import difflib
import json
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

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


def _locate_and_replace_selector(
    source_text: str,
    original_selector: str,
    proposed_selector: str,
) -> str | None:
    if original_selector in source_text:
        return source_text.replace(original_selector, proposed_selector)
    escaped_orig = json.dumps(original_selector)[1:-1]
    escaped_prop = json.dumps(proposed_selector)[1:-1]
    if escaped_orig != original_selector and escaped_orig in source_text:
        return source_text.replace(escaped_orig, escaped_prop)
    return None


def _resolve_target_within_root(target_file: Path, root_dir: Path) -> Path:
    resolved_root = root_dir.resolve()
    candidate = target_file if target_file.is_absolute() else (resolved_root / target_file)
    resolved_target = candidate.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(
            f"Refusing to patch target file outside workspace root '{resolved_root}': {target_file}"
        )
    if not resolved_target.is_file():
        raise ValueError(f"Target file for healing patch does not exist: {resolved_target}")
    return resolved_target


def apply_or_update_healing_proposal(
    *,
    proposal_file: Path,
    root_dir: Path,
    decision: Literal["approved", "rejected"] = "approved",
    proposal_id: str | None = None,
    target_file: Path | None = None,
    apply_patch: bool = False,
    approved: bool = False,
    actor: str = "human",
) -> dict[str, Any]:
    """Approve, reject, or apply a HealingProposal without altering historical run failures."""
    if not proposal_file.is_file():
        raise ValueError(f"Proposal artifact not found: {proposal_file}")

    raw_payload = json.loads(proposal_file.read_text(encoding="utf-8"))
    wrapped_payload: dict[str, Any] | None = None
    if isinstance(raw_payload, dict) and isinstance(raw_payload.get("healing_proposals"), list):
        container_kind = "wrapped"
        wrapped_payload = cast(dict[str, Any], raw_payload)
        raw_items: list[Any] = list(wrapped_payload["healing_proposals"])
    elif isinstance(raw_payload, list):
        container_kind = "list"
        raw_items = list(raw_payload)
    elif isinstance(raw_payload, dict) and "proposal_id" in raw_payload:
        container_kind = "single"
        raw_items = [raw_payload]
    else:
        raise ValueError(
            f"Unsupported healing proposal format in '{proposal_file}': "
            "expected HealingProposal object, list, or replay-report dict."
        )

    if not raw_items:
        raise ValueError(f"No healing proposals found inside '{proposal_file}'.")

    proposals = [HealingProposal.model_validate(item) for item in raw_items]
    target_idx: int | None = None
    if proposal_id is not None:
        for idx, prop in enumerate(proposals):
            if prop.proposal_id == proposal_id:
                target_idx = idx
                break
        if target_idx is None:
            raise ValueError(
                f"Healing proposal '{proposal_id}' not found inside '{proposal_file}'."
            )
    elif len(proposals) == 1:
        target_idx = 0
    else:
        available = ", ".join(p.proposal_id for p in proposals)
        raise ValueError(
            f"Multiple healing proposals exist in '{proposal_file}' ({available}); "
            "pass proposal_id explicitly."
        )

    if decision == "approved" and not approved:
        raise ValueError(
            "Approving or applying a healing proposal requires explicit confirmation "
            "(approved=True)."
        )

    selected = proposals[target_idx]
    now_iso = datetime.now(UTC).isoformat()

    applied = False
    applied_target: str | None = selected.applied_target_file
    updated_diff = selected.patch_diff

    if decision == "rejected":
        new_status: Literal["pending_approval", "approved", "applied", "rejected"] = "rejected"
    else:
        new_status = "approved"
        if apply_patch:
            candidate_target = target_file
            if candidate_target is None:
                inferred = (root_dir / selected.target_test).resolve()
                if inferred.is_file() and inferred.is_relative_to(root_dir.resolve()):
                    candidate_target = inferred
            if candidate_target is None:
                raise ValueError(
                    "Applying a healing proposal requires --target-file pointing to an "
                    "existing file under the workspace root."
                )
            resolved_target = _resolve_target_within_root(candidate_target, root_dir)
            orig_text = resolved_target.read_text(encoding="utf-8")
            patched_text = _locate_and_replace_selector(
                orig_text,
                selected.original_selector,
                selected.proposed_selector,
            )
            if patched_text is None:
                raise ValueError(
                    f"Original selector {selected.original_selector!r} was not found in "
                    f"'{resolved_target}'."
                )
            resolved_target.write_text(patched_text, encoding="utf-8")
            diff_lines = difflib.unified_diff(
                orig_text.splitlines(keepends=True),
                patched_text.splitlines(keepends=True),
                fromfile=f"a/{resolved_target.name}",
                tofile=f"b/{resolved_target.name}",
            )
            rendered_diff = "".join(diff_lines)
            if rendered_diff:
                updated_diff = rendered_diff
            new_status = "applied"
            applied = True
            applied_target = str(resolved_target)

    updated = selected.model_copy(
        update={
            "status": new_status,
            "approved_by": actor,
            "approved_at": now_iso,
            "applied_target_file": applied_target,
            "patch_diff": updated_diff,
            "original_failure_preserved": True,
        }
    )
    proposals[target_idx] = updated

    if container_kind == "single":
        out_payload: Any = updated.model_dump(mode="json")
    elif container_kind == "list":
        out_payload = [p.model_dump(mode="json") for p in proposals]
    else:
        assert wrapped_payload is not None
        wrapped_payload["healing_proposals"] = [p.model_dump(mode="json") for p in proposals]
        wrapped_payload["original_failure_preserved"] = True
        out_payload = wrapped_payload

    proposal_file.write_text(json.dumps(out_payload, indent=2, default=str), encoding="utf-8")

    return {
        "proposal_id": updated.proposal_id,
        "status": updated.status,
        "target_test": updated.target_test,
        "target_step_index": updated.target_step_index,
        "original_selector": updated.original_selector,
        "proposed_selector": updated.proposed_selector,
        "confidence": updated.confidence,
        "approved_by": updated.approved_by,
        "approved_at": updated.approved_at,
        "applied": applied,
        "applied_target_file": updated.applied_target_file,
        "patch_diff": updated.patch_diff,
        "proposal_file": str(proposal_file),
        "original_failure_preserved": True,
        "historical_runs_mutated": False,
    }
