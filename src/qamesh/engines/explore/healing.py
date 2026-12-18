"""DOM candidate extractor and transparent, non-silent self-healing analyzer."""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from qamesh.core.execution.approval import (
    compute_proposal_approval_digest,
    resolve_approval_secret,
    resolve_approver_provenance,
    validate_healing_patch_target,
    verify_proposal_approval_digest,
    verify_trusted_approval,
)
from qamesh.core.execution.locks import SessionLockManager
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


_CODE_EXTENSIONS: frozenset[str] = frozenset({".py", ".ts", ".js", ".tsx", ".jsx", ".mjs"})
_STRING_LITERAL_RE = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""")
_VALID_HEALING_STATUSES: frozenset[str] = frozenset({"pending_approval", "approved"})


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _format_code_string_literal(value: str, preferred_quote: str) -> str:
    if preferred_quote == '"' and '"' not in value and "\n" not in value and "\\" not in value:
        return f'"{value}"'
    if preferred_quote == "'" and "'" not in value and "\n" not in value and "\\" not in value:
        return f"'{value}'"
    # Fall back to safe single/double repr so quotes inside value stay syntactically valid
    if "'" not in value and "\n" not in value and "\\" not in value:
        return f"'{value}'"
    return json.dumps(value)


def _unescape_literal(raw_inner: str) -> str:
    return raw_inner.replace(r"\"", '"').replace(r"\'", "'").replace(r"\\", "\\")


def _locate_and_replace_selector(
    source_text: str,
    original_selector: str,
    proposed_selector: str,
    *,
    target_path: Path | None = None,
) -> str | None:
    if not original_selector:
        return None
    suffix = target_path.suffix.lower() if target_path is not None else ".py"
    lines = source_text.splitlines(keepends=True)
    replaced_count = 0
    out_lines: list[str] = []

    if suffix in {".yaml", ".yml"}:
        selector_kv_re = re.compile(r"^(\s*(?:-\s+)?selector\s*:\s*)(.+?)(\r?\n?)$")
        for line in lines:
            match = selector_kv_re.match(line)
            if match:
                prefix, raw_val, eol = match.group(1), match.group(2).strip(), match.group(3)
                unquoted = raw_val
                if len(raw_val) >= 2 and raw_val[0] == raw_val[-1] and raw_val[0] in {"'", '"'}:
                    unquoted = _unescape_literal(raw_val[1:-1])
                if unquoted == original_selector:
                    safe_val = json.dumps(proposed_selector)
                    out_lines.append(f"{prefix}{safe_val}{eol}")
                    replaced_count += 1
                    continue
            out_lines.append(line)
    else:
        for line in lines:
            stripped = line.lstrip()
            comment_prefix = "//" if suffix in {".ts", ".js", ".tsx", ".jsx", ".mjs"} else "#"
            if stripped.startswith(comment_prefix):
                out_lines.append(line)
                continue

            line_replaced = False

            def _sub_literal(match: re.Match[str]) -> str:
                nonlocal replaced_count, line_replaced
                quote, inner = match.group(1), match.group(2)
                if _unescape_literal(inner) == original_selector:
                    replaced_count += 1
                    line_replaced = True
                    return _format_code_string_literal(proposed_selector, quote)
                return match.group(0)

            new_line = _STRING_LITERAL_RE.sub(_sub_literal, line)
            out_lines.append(new_line if line_replaced else line)

    if replaced_count == 0:
        return None
    return "".join(out_lines)


def _resolve_target_within_root(target_file: Path, root_dir: Path) -> Path:
    return validate_healing_patch_target(target_file, root_dir=root_dir)


def apply_or_update_healing_proposal(
    *,
    proposal_file: Path,
    root_dir: Path,
    decision: Literal["approved", "rejected"] = "approved",
    proposal_id: str | None = None,
    target_file: Path | None = None,
    apply_patch: bool = False,
    approved: bool = False,
    approval_token: str | None = None,
    configured_approval_secret: str | None = None,
    interactive_confirmed: bool = False,
    channel: Literal["cli", "mcp", "python"] = "python",
    actor: str | None = None,
) -> dict[str, Any]:
    """Approve, reject, or apply a HealingProposal behind a trusted approval boundary."""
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

    if decision == "approved" and not apply_patch:
        verification = verify_trusted_approval(
            action="approve_healing_proposal",
            channel=channel,
            approval_token=approval_token,
            configured_secret=configured_approval_secret,
            interactive_confirmed=interactive_confirmed,
            explicit_approver=actor,
        )
    elif apply_patch:
        if decision == "rejected":
            raise ValueError("Cannot pass apply_patch=True when decision='rejected'.")
        verification = verify_trusted_approval(
            action="apply_healing_proposal",
            channel=channel,
            approval_token=approval_token,
            configured_secret=configured_approval_secret,
            interactive_confirmed=interactive_confirmed,
            explicit_approver=actor,
        )
    else:
        verification = None

    if verification is not None:
        resolved_actor = verification.approver
        actor_verified = verification.identity_verified
        actor_source = verification.identity_source
        actor_assurance = verification.identity_assurance
        actor_claimed = verification.claimed_approver
    else:
        resolved_actor, actor_verified, actor_source, actor_claimed, actor_assurance = (
            resolve_approver_provenance(
                channel=channel,
                interactive_confirmed=interactive_confirmed,
                explicit_approver=actor,
            )
        )
    lock_dir = root_dir.resolve() / ".qamesh" / ".locks"
    locks = SessionLockManager(lock_dir=lock_dir)
    lock_key = f"healing:{proposal_file.resolve()}"

    with locks.hold(lock_key, resolved_actor, wait_timeout_seconds=5.0):
        selected = proposals[target_idx]
        if selected.status not in _VALID_HEALING_STATUSES:
            raise ValueError(
                f"Healing proposal '{selected.proposal_id}' is in terminal status "
                f"'{selected.status}' and cannot be modified."
            )
        if decision == "rejected" and selected.status != "pending_approval":
            raise ValueError(
                f"Only 'pending_approval' proposals can be rejected "
                f"(current status: '{selected.status}')."
            )
        if not apply_patch and decision == "approved" and selected.status != "pending_approval":
            raise ValueError(
                f"Healing proposal '{selected.proposal_id}' has status '{selected.status}' "
                "and is already approved."
            )
        if apply_patch and selected.status != "approved":
            raise ValueError(
                f"Healing proposal '{selected.proposal_id}' has status '{selected.status}'; "
                "explicit human review (status='approved') is required before applying changes."
            )

        now_iso = datetime.now(UTC).isoformat()

        applied = False
        applied_target: str | None = selected.applied_target_file
        backup_path_str: str | None = selected.original_backup_path
        updated_diff = selected.patch_diff
        approved_by_out = selected.approved_by
        approved_at_out = selected.approved_at
        approved_channel_out = selected.approved_channel
        approved_verified_out = selected.approved_identity_verified
        approved_source_out = selected.approved_identity_source
        approved_assurance_out = selected.approved_identity_assurance
        claimed_approver_out = selected.claimed_approver
        approval_digest_out = selected.approval_digest

        if decision == "rejected":
            new_status: Literal["pending_approval", "approved", "applied", "rejected"] = "rejected"
            approved_by_out = resolved_actor
            approved_at_out = now_iso
            approved_channel_out = f"{channel}:reject"
            approved_verified_out = actor_verified
            approved_source_out = actor_source
            approved_assurance_out = actor_assurance
            claimed_approver_out = actor_claimed
        elif apply_patch:
            secret = resolve_approval_secret(configured_approval_secret)
            verify_proposal_approval_digest(
                expected_digest=selected.approval_digest,
                proposal_id=selected.proposal_id,
                target_test=selected.target_test,
                original_selector=selected.original_selector,
                proposed_selector=selected.proposed_selector,
                approved_by=selected.approved_by,
                approved_at=selected.approved_at,
                approved_identity_verified=selected.approved_identity_verified,
                approved_identity_source=selected.approved_identity_source,
                approved_identity_assurance=selected.approved_identity_assurance,
                claimed_approver=selected.claimed_approver,
                secret=secret,
            )
            _ = approved  # Caller-supplied boolean is never relied on for authorization.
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
                target_path=resolved_target,
            )
            if patched_text is None:
                raise ValueError(
                    f"Original selector {selected.original_selector!r} was not found as a "
                    f"complete selector literal in '{resolved_target}'."
                )
            backups_dir = root_dir.resolve() / ".qamesh" / "healing-backups"
            backups_dir.mkdir(parents=True, exist_ok=True)
            backup_file = backups_dir / f"{selected.proposal_id}_{resolved_target.name}.orig"
            _atomic_write_text(backup_file, orig_text)
            backup_path_str = str(backup_file)
            _atomic_write_text(resolved_target, patched_text)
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
        else:
            new_status = "approved"
            assert verification is not None
            approved_by_out = verification.approver
            approved_at_out = now_iso
            approved_channel_out = verification.channel
            approved_verified_out = verification.identity_verified
            approved_source_out = verification.identity_source
            approved_assurance_out = verification.identity_assurance
            claimed_approver_out = verification.claimed_approver
            approval_digest_out = compute_proposal_approval_digest(
                proposal_id=selected.proposal_id,
                target_test=selected.target_test,
                original_selector=selected.original_selector,
                proposed_selector=selected.proposed_selector,
                approved_by=approved_by_out,
                approved_at=approved_at_out,
                approved_identity_verified=approved_verified_out,
                approved_identity_source=approved_source_out,
                approved_identity_assurance=approved_assurance_out,
                claimed_approver=claimed_approver_out,
                secret=verification.secret_used,
            )

        updated = selected.model_copy(
            update={
                "status": new_status,
                "approved_by": approved_by_out,
                "approved_at": approved_at_out,
                "approved_channel": approved_channel_out,
                "approved_identity_verified": approved_verified_out,
                "approved_identity_source": approved_source_out,
                "approved_identity_assurance": approved_assurance_out,
                "claimed_approver": claimed_approver_out,
                "approval_digest": approval_digest_out,
                "applied_target_file": applied_target,
                "original_backup_path": backup_path_str,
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

        _atomic_write_text(proposal_file, json.dumps(out_payload, indent=2, default=str))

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
        "approved_channel": updated.approved_channel,
        "approved_identity_verified": updated.approved_identity_verified,
        "approved_identity_source": updated.approved_identity_source,
        "approved_identity_assurance": updated.approved_identity_assurance,
        "claimed_approver": updated.claimed_approver,
        "applied": applied,
        "applied_target_file": updated.applied_target_file,
        "original_backup_path": updated.original_backup_path,
        "patch_diff": updated.patch_diff,
        "proposal_file": str(proposal_file),
        "original_failure_preserved": True,
        "historical_runs_mutated": False,
    }
