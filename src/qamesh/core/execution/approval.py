"""Trusted human-approval verification and destination confinement helpers."""

from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from qamesh.core.execution.policy import PermissionDeniedError

APPROVAL_TOKEN_ENV_VAR = "QAMESH_APPROVAL_TOKEN"
APPROVER_ENV_VAR = "QAMESH_APPROVER"

_PLACEHOLDER_APPROVERS: frozenset[str] = frozenset(
    {
        "",
        "human",
        "cli_human",
        "mcp_author",
        "unknown",
        "default",
        "agent",
        "ai",
        "bot",
        "auto",
        "system",
    }
)
_SAFE_APPROVER_RE = re.compile(r"^[A-Za-z0-9._@-]{2,128}$")
_PROTECTED_PATH_PARTS: frozenset[str] = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        ".clean-venv",
        "src",
        "dashboard",
        "docs",
        "node_modules",
    }
)
_PROTECTED_ROOT_FILES: frozenset[str] = frozenset(
    {
        "pyproject.toml",
        "qamesh.yaml",
        "qamesh.yml",
        "package.json",
        "pnpm-lock.yaml",
        "uv.lock",
        "readme.md",
        "changelog.md",
        "contributing.md",
    }
)
_GENERATED_ALLOWED_TOP_DIRS: frozenset[str] = frozenset(
    {
        "tests",
        "test",
        "e2e",
        "qa",
        "generated",
        "drafts",
        ".qamesh",
    }
)


@dataclass(frozen=True, slots=True)
class ApprovalVerification:
    """Verified approval provenance bound to a trusted out-of-band boundary."""

    approver: str
    channel: str
    secret_used: str | None = None


def resolve_approval_secret(configured_secret: str | None = None) -> str | None:
    """Return configured or environment out-of-band approval token if non-empty."""
    env_secret = os.environ.get(APPROVAL_TOKEN_ENV_VAR)
    if env_secret is not None and env_secret.strip():
        return env_secret.strip()
    if configured_secret is not None and configured_secret.strip():
        return configured_secret.strip()
    return None


def resolve_approver_identity(explicit_approver: str | None = None) -> str:
    """Resolve an authentic, non-placeholder operator identity."""
    candidate = explicit_approver.strip() if explicit_approver is not None else ""
    if candidate:
        lowered = candidate.lower()
        if lowered in _PLACEHOLDER_APPROVERS:
            raise PermissionDeniedError(
                f"Approver identity '{candidate}' is a generic placeholder and cannot be accepted."
            )
        if not _SAFE_APPROVER_RE.fullmatch(candidate):
            raise PermissionDeniedError("Approver identity contains invalid characters or length.")
        return candidate

    env_approver = os.environ.get(APPROVER_ENV_VAR, "").strip()
    if (
        env_approver
        and env_approver.lower() not in _PLACEHOLDER_APPROVERS
        and _SAFE_APPROVER_RE.fullmatch(env_approver)
    ):
        return env_approver if "@" in env_approver else f"{env_approver}@{socket.gethostname()}"

    os_user = (
        os.environ.get("USER") or os.environ.get("USERNAME") or getpass.getuser() or ""
    ).strip()
    if not os_user or os_user.lower() in _PLACEHOLDER_APPROVERS:
        raise PermissionDeniedError(
            "Unable to verify an authentic OS user/approver identity for healing approval."
        )
    host = socket.gethostname().strip() or "localhost"
    return f"{os_user}@{host}"


def verify_trusted_approval(
    *,
    action: str,
    channel: Literal["cli", "mcp", "python"],
    approval_token: str | None = None,
    configured_secret: str | None = None,
    interactive_confirmed: bool = False,
    explicit_approver: str | None = None,
) -> ApprovalVerification:
    """Verify approval via out-of-band secret or interactive CLI confirmation.

    Caller-supplied boolean ``approved=True`` alone is intentionally rejected across
    all channels so automated callers cannot self-authorize file writes or patching.
    """
    expected_secret = resolve_approval_secret(configured_secret)
    provided = approval_token.strip() if approval_token is not None else ""

    if provided:
        if expected_secret is None:
            raise PermissionDeniedError(
                f"Out-of-band approval token was provided for '{action}', but no "
                f"{APPROVAL_TOKEN_ENV_VAR} or mcp.approval_token secret is configured."
            )
        if not hmac.compare_digest(provided.encode("utf-8"), expected_secret.encode("utf-8")):
            raise PermissionDeniedError(f"Invalid approval_token for '{action}'.")
        approver = resolve_approver_identity(explicit_approver)
        return ApprovalVerification(
            approver=approver,
            channel=f"{channel}:token",
            secret_used=expected_secret,
        )

    if channel == "cli" and interactive_confirmed:
        approver = resolve_approver_identity(explicit_approver)
        return ApprovalVerification(
            approver=approver,
            channel="cli:interactive",
            secret_used=expected_secret,
        )

    raise PermissionDeniedError(
        f"Trusted human authorization is required for '{action}'. "
        "Caller-supplied approved=True alone is disabled: provide a valid out-of-band "
        f"approval_token matching {APPROVAL_TOKEN_ENV_VAR} / mcp.approval_token, or review "
        "interactively via 'qamesh explore approve'."
    )


def compute_proposal_approval_digest(
    *,
    proposal_id: str,
    target_test: str,
    original_selector: str,
    proposed_selector: str,
    approved_by: str,
    approved_at: str,
    secret: str | None = None,
) -> str:
    """Compute a tamper-evident digest binding an approved proposal to its selectors & reviewer."""
    canonical = json.dumps(
        {
            "proposal_id": proposal_id,
            "target_test": target_test,
            "original_selector": original_selector,
            "proposed_selector": proposed_selector,
            "approved_by": approved_by,
            "approved_at": approved_at,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if secret is not None and secret.strip():
        mac = hmac.new(secret.strip().encode("utf-8"), canonical, hashlib.sha256).hexdigest()
        return f"hmac-sha256:{mac}"
    digest = hashlib.sha256(canonical).hexdigest()
    return f"sha256:{digest}"


def verify_proposal_approval_digest(
    *,
    expected_digest: str | None,
    proposal_id: str,
    target_test: str,
    original_selector: str,
    proposed_selector: str,
    approved_by: str | None,
    approved_at: str | None,
    secret: str | None = None,
) -> None:
    """Verify recorded approval identity, timestamp, and optional approval digest integrity."""
    if not approved_by or approved_by.strip().lower() in _PLACEHOLDER_APPROVERS:
        raise PermissionDeniedError(
            f"Proposal '{proposal_id}' lacks a valid recorded approver identity."
        )
    if not approved_at or not approved_at.strip():
        raise PermissionDeniedError(
            f"Proposal '{proposal_id}' lacks a recorded approval timestamp."
        )
    if expected_digest is None:
        return
    if expected_digest.startswith("hmac-sha256:"):
        if secret is None or not secret.strip():
            raise PermissionDeniedError(
                f"Proposal '{proposal_id}' carries an HMAC approval signature, but "
                f"{APPROVAL_TOKEN_ENV_VAR} / mcp.approval_token is not configured to verify it."
            )
        recomputed = compute_proposal_approval_digest(
            proposal_id=proposal_id,
            target_test=target_test,
            original_selector=original_selector,
            proposed_selector=proposed_selector,
            approved_by=approved_by,
            approved_at=approved_at,
            secret=secret,
        )
    else:
        recomputed = compute_proposal_approval_digest(
            proposal_id=proposal_id,
            target_test=target_test,
            original_selector=original_selector,
            proposed_selector=proposed_selector,
            approved_by=approved_by,
            approved_at=approved_at,
            secret=None,
        )
    if not hmac.compare_digest(expected_digest.encode("utf-8"), recomputed.encode("utf-8")):
        raise PermissionDeniedError(
            f"Proposal '{proposal_id}' approval integrity check failed; selectors or "
            "reviewer metadata may have been modified after review."
        )


def _assert_not_protected_destination(
    resolved_target: Path,
    *,
    resolved_root: Path,
    allow_dot_qamesh_generated: bool,
) -> None:
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(
            f"Destination path '{resolved_target}' escapes workspace root '{resolved_root}'."
        )
    rel = resolved_target.relative_to(resolved_root)
    parts = [p for p in rel.parts if p and p != "."]
    if not parts:
        raise ValueError("Destination path cannot be the workspace root directory.")
    lower_parts = [p.lower() for p in parts]
    if lower_parts[-1] in _PROTECTED_ROOT_FILES:
        raise ValueError(f"Refusing to write to protected workspace file '{rel}'.")
    for idx, part in enumerate(lower_parts):
        if part in _PROTECTED_PATH_PARTS:
            raise ValueError(f"Refusing to write generated files inside protected path '{rel}'.")
        if part.startswith("."):
            if (
                allow_dot_qamesh_generated
                and idx == 0
                and part == ".qamesh"
                and len(lower_parts) >= 3
                and lower_parts[1] in {"generated", "drafts"}
            ):
                continue
            raise ValueError(f"Refusing to write inside hidden directory '{rel}'.")


def validate_generated_test_destination(
    output_path: str | Path,
    *,
    root_dir: Path,
    draft_format: Literal["pytest", "yaml"],
    allow_overwrite: bool = False,
) -> Path:
    """Restrict generated test drafts to dedicated test directories & safe test filenames."""
    resolved_root = root_dir.resolve()
    raw = Path(output_path)
    candidate = raw if raw.is_absolute() else (resolved_root / raw)
    # Reject symlinks anywhere along destination parent/file
    cur = candidate.parent
    while cur != cur.parent and cur.is_relative_to(resolved_root):
        if cur.is_symlink():
            raise ValueError(f"Symlink destination parent not permitted: '{cur}'.")
        cur = cur.parent
    if candidate.is_symlink():
        raise ValueError(f"Symlink destination not permitted: '{candidate}'.")

    resolved_out = candidate.resolve()
    _assert_not_protected_destination(
        resolved_out,
        resolved_root=resolved_root,
        allow_dot_qamesh_generated=True,
    )
    rel = resolved_out.relative_to(resolved_root)
    rel_parts = [p.lower() for p in rel.parts]
    top_dir = rel_parts[0] if len(rel_parts) >= 2 else ""
    if top_dir not in _GENERATED_ALLOWED_TOP_DIRS:
        raise ValueError(
            f"Generated test destination '{rel}' must reside inside a test/draft directory "
            f"({', '.join(sorted(_GENERATED_ALLOWED_TOP_DIRS))})."
        )

    filename = resolved_out.name.lower()
    if draft_format == "pytest":
        if not (
            filename.endswith(".py")
            and (filename.startswith("test_") or filename.endswith("_test.py"))
        ):
            raise ValueError(
                f"Generated pytest destination '{rel}' must end with '.py' and match "
                "'test_*.py' or '*_test.py'."
            )
    else:
        if resolved_out.suffix.lower() not in {".yaml", ".yml"}:
            raise ValueError(
                f"Generated YAML destination '{rel}' must use '.yaml' or '.yml' extension."
            )

    if resolved_out.exists() and not allow_overwrite:
        raise ValueError(f"Refusing to overwrite existing test file '{rel}' with generated draft.")
    return resolved_out


def validate_healing_patch_target(
    target_file: Path,
    *,
    root_dir: Path,
) -> Path:
    """Confine healing selector patches to existing test/spec files inside *root_dir*."""
    resolved_root = root_dir.resolve()
    candidate = target_file if target_file.is_absolute() else (resolved_root / target_file)
    if candidate.is_symlink():
        raise ValueError(f"Refusing to patch symlink target '{target_file}'.")
    resolved_target = candidate.resolve()
    _assert_not_protected_destination(
        resolved_target,
        resolved_root=resolved_root,
        allow_dot_qamesh_generated=False,
    )
    if not resolved_target.is_file():
        raise ValueError(f"Target file for healing patch does not exist: {resolved_target}")

    name = resolved_target.name.lower()
    is_test_code = resolved_target.suffix.lower() in {
        ".py",
        ".ts",
        ".js",
        ".tsx",
        ".jsx",
        ".mjs",
    } and (
        name.startswith("test_")
        or name.endswith("_test.py")
        or ".spec." in name
        or ".test." in name
        or "tests" in {p.lower() for p in resolved_target.relative_to(resolved_root).parts[:-1]}
    )
    is_yaml_suite = resolved_target.suffix.lower() in {".yaml", ".yml"}
    if not (is_test_code or is_yaml_suite):
        raise ValueError(
            f"Refusing to patch non-test file '{resolved_target.relative_to(resolved_root)}'."
        )
    return resolved_target
