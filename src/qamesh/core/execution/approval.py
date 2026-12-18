"""Trusted human-approval verification and destination confinement helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import getpass
import hashlib
import hmac
import json
import os
import re
import socket
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import yaml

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
_HEALING_YAML_ALLOWED_TOP_DIRS: frozenset[str] = frozenset(
    {
        "tests",
        "test",
        "e2e",
        "qa",
        "suites",
        "generated",
        "drafts",
    }
)
_DISALLOWED_MANIFEST_YAML_KEYS: frozenset[str] = frozenset(
    {
        "apiversion",
        "kind",
        "jobs",
        "workflows",
        "services",
        "volumes",
        "networks",
        "engines",
        "storage",
        "mcp",
        "providers",
        "notifiers",
        "database",
        "server",
    }
)


_IDENTITY_ASSURANCE_TYPE = Literal[
    "caller_claimed",
    "host_env_asserted",
    "host_os_process",
    "host_os_session",
    "independently_authenticated",
]


@dataclass(frozen=True, slots=True)
class ApprovalVerification:
    """Verified approval provenance distinguishing host assertions from independent auth."""

    approver: str
    channel: str
    identity_verified: bool = False
    identity_source: str = "unverified"
    identity_assurance: str = "caller_claimed"
    claimed_approver: str | None = None
    secret_used: str | None = None


def resolve_approval_secret(configured_secret: str | None = None) -> str | None:
    """Return configured or environment out-of-band approval token if non-empty."""
    env_secret = os.environ.get(APPROVAL_TOKEN_ENV_VAR)
    if env_secret is not None and env_secret.strip():
        return env_secret.strip()
    if configured_secret is not None and configured_secret.strip():
        return configured_secret.strip()
    return None


def _validate_explicit_approver(explicit_approver: str | None) -> str | None:
    if explicit_approver is None:
        return None
    candidate = explicit_approver.strip()
    if not candidate:
        return None
    if candidate.lower() in _PLACEHOLDER_APPROVERS:
        raise PermissionDeniedError(
            f"Approver identity '{candidate}' is a generic placeholder and cannot be accepted."
        )
    if not _SAFE_APPROVER_RE.fullmatch(candidate):
        raise PermissionDeniedError("Approver identity contains invalid characters or length.")
    return candidate


def _get_kernel_os_username() -> str | None:
    """Query kernel/Win32 process identity facilities without trusting env vars."""
    if sys.platform == "win32":
        try:
            windll = getattr(ctypes, "windll", None)
            if windll is not None:
                advapi32 = windll.advapi32
                advapi32.GetUserNameW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
                advapi32.GetUserNameW.restype = wintypes.BOOL
                size = wintypes.DWORD(257)
                buf = ctypes.create_unicode_buffer(size.value)
                if advapi32.GetUserNameW(buf, ctypes.byref(size)):
                    candidate = buf.value.strip()
                    if candidate:
                        return candidate
        except Exception:
            pass
    else:
        try:
            import pwd

            getuid_fn = getattr(os, "getuid", None)
            if callable(getuid_fn):
                uid = int(getuid_fn())
                pw_name = str(pwd.getpwuid(uid).pw_name or "").strip()
                if pw_name:
                    return pw_name
        except Exception:
            pass
    return None


def _resolve_host_env_approver() -> str | None:
    """Read host-asserted QAMESH_APPROVER environment variable (never independently verified).

    Trust assumptions:
    - ``QAMESH_APPROVER`` is supplied by the process host environment (for example CI job
      metadata or an operator's shell session), NOT verified by an external IdP or signature.
    - Any local user or subprocess that controls process environment variables can set it,
      so it must always be recorded as host-asserted (``identity_verified=False``,
      ``identity_source="host_env"``) rather than independently authenticated.
    """
    env_approver = os.environ.get(APPROVER_ENV_VAR, "").strip()
    if (
        env_approver
        and env_approver.lower() not in _PLACEHOLDER_APPROVERS
        and _SAFE_APPROVER_RE.fullmatch(env_approver)
    ):
        return env_approver if "@" in env_approver else f"{env_approver}@{socket.gethostname()}"
    return None


def _resolve_os_operator_identity_detail() -> tuple[str | None, bool]:
    """Return ``(operator@host, from_kernel_facility)``, preferring OS kernel APIs."""
    host = socket.gethostname().strip() or "localhost"
    kernel_user = _get_kernel_os_username()
    if kernel_user and kernel_user.lower() not in _PLACEHOLDER_APPROVERS:
        return f"{kernel_user}@{host}", True

    env_user = (os.environ.get("USER") or os.environ.get("USERNAME") or "").strip()
    if not env_user:
        try:
            env_user = (getpass.getuser() or "").strip()
        except Exception:
            env_user = ""
    if not env_user or env_user.lower() in _PLACEHOLDER_APPROVERS:
        return None, False
    return f"{env_user}@{host}", False


def resolve_approver_identity(explicit_approver: str | None = None) -> str:
    """Resolve a host-preferred operator identity, validating any explicit claim."""
    claimed = _validate_explicit_approver(explicit_approver)
    host_env = _resolve_host_env_approver()
    if host_env is not None:
        return host_env
    os_id, from_kernel = _resolve_os_operator_identity_detail()
    if os_id is not None and from_kernel:
        return f"unverified:{claimed}" if claimed is not None else os_id
    if os_id is not None:
        return f"unverified:{claimed}" if claimed is not None else os_id
    if claimed is not None:
        return f"unverified:{claimed}"
    raise PermissionDeniedError(
        "Unable to verify an authentic OS user/approver identity for healing approval."
    )


def resolve_approver_provenance(
    *,
    channel: Literal["cli", "mcp", "python"],
    interactive_confirmed: bool = False,
    explicit_approver: str | None = None,
) -> tuple[str, bool, str, str | None, str]:
    """Return ``(recorded_identity, independently_authenticated, source, claimed, assurance)``.

    Identity provenance distinguishes:
    - ``host_env`` (``QAMESH_APPROVER``): host-asserted env var; overrides caller claims
      but is NEVER independently authenticated (``independently_authenticated=False``).
    - ``os_kernel_interactive`` / ``os_env_interactive``: interactive CLI operator identity,
      preferring OS kernel/token facilities (POSIX ``pwd.getpwuid(os.getuid())`` or Win32
      ``GetUserNameW``) over spoofable ``USER``/``USERNAME`` env vars. Still local host-OS
      asserted unless an external identity provider is introduced.
    - ``caller_claimed`` / ``shared_token_process`` / ``host_os_process``: shared-token
      possession proofs without independent user authentication.
    """
    claimed = _validate_explicit_approver(explicit_approver)
    host_env = _resolve_host_env_approver()
    if host_env is not None:
        recorded_claim = claimed if (claimed is not None and claimed != host_env) else None
        return host_env, False, "host_env", recorded_claim, "host_env_asserted"

    os_id, from_kernel = _resolve_os_operator_identity_detail()
    if channel == "cli" and interactive_confirmed and os_id is not None:
        recorded_claim = claimed if (claimed is not None and claimed != os_id) else None
        if from_kernel:
            return os_id, False, "os_kernel_interactive", recorded_claim, "host_os_session"
        return os_id, False, "os_env_interactive", recorded_claim, "host_env_asserted"

    if claimed is not None:
        return f"unverified:{claimed}", False, "caller_claimed", claimed, "caller_claimed"

    if os_id is not None:
        if from_kernel:
            return (
                f"host-os:{os_id}",
                False,
                "host_os_process",
                None,
                "host_os_process",
            )
        return (
            f"unverified-token:{os_id}",
            False,
            "shared_token_env",
            None,
            "host_env_asserted",
        )

    raise PermissionDeniedError(
        "Unable to resolve an approver identity: set QAMESH_APPROVER or run with a "
        "non-placeholder OS user / approver identifier."
    )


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
    Shared-token approvals distinguish trusted host identity from caller claims.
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
        approver, verified, source, claimed, assurance = resolve_approver_provenance(
            channel=channel,
            interactive_confirmed=interactive_confirmed,
            explicit_approver=explicit_approver,
        )
        return ApprovalVerification(
            approver=approver,
            channel=f"{channel}:token",
            identity_verified=verified,
            identity_source=source,
            identity_assurance=assurance,
            claimed_approver=claimed,
            secret_used=expected_secret,
        )

    if channel == "cli" and interactive_confirmed:
        approver, verified, source, claimed, assurance = resolve_approver_provenance(
            channel="cli",
            interactive_confirmed=True,
            explicit_approver=explicit_approver,
        )
        return ApprovalVerification(
            approver=approver,
            channel="cli:interactive",
            identity_verified=verified,
            identity_source=source,
            identity_assurance=assurance,
            claimed_approver=claimed,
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
    approved_identity_verified: bool | None = None,
    approved_identity_source: str | None = None,
    approved_identity_assurance: str | None = None,
    claimed_approver: str | None = None,
    secret: str | None = None,
) -> str:
    """Compute a tamper-evident digest binding an approved proposal to selectors & provenance."""
    payload: dict[str, Any] = {
        "proposal_id": proposal_id,
        "target_test": target_test,
        "original_selector": original_selector,
        "proposed_selector": proposed_selector,
        "approved_by": approved_by,
        "approved_at": approved_at,
    }
    if (
        approved_identity_verified is not None
        or approved_identity_source is not None
        or claimed_approver is not None
    ):
        payload["approved_identity_verified"] = approved_identity_verified
        payload["approved_identity_source"] = approved_identity_source
        payload["claimed_approver"] = claimed_approver
    if approved_identity_assurance is not None:
        payload["approved_identity_assurance"] = approved_identity_assurance
    canonical = json.dumps(
        payload,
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
    approved_identity_verified: bool | None = None,
    approved_identity_source: str | None = None,
    approved_identity_assurance: str | None = None,
    claimed_approver: str | None = None,
    secret: str | None = None,
) -> None:
    """Verify recorded approval identity, provenance, timestamp, and optional digest integrity."""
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
            approved_identity_verified=approved_identity_verified,
            approved_identity_source=approved_identity_source,
            approved_identity_assurance=approved_identity_assurance,
            claimed_approver=claimed_approver,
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
            approved_identity_verified=approved_identity_verified,
            approved_identity_source=approved_identity_source,
            approved_identity_assurance=approved_identity_assurance,
            claimed_approver=claimed_approver,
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


def _assert_no_symlink_components(candidate: Path, *, resolved_root: Path) -> None:
    cur = candidate.parent
    while cur != cur.parent and cur.is_relative_to(resolved_root):
        if cur.is_symlink():
            raise ValueError(f"Symlink destination parent not permitted: '{cur}'.")
        cur = cur.parent
    if candidate.is_symlink():
        raise ValueError(f"Symlink target not permitted: '{candidate}'.")


def _has_qamesh_step_items(raw_steps: Any) -> bool:
    if not isinstance(raw_steps, list) or not raw_steps:
        return False
    steps = cast(list[object], raw_steps)
    for step in steps:
        if isinstance(step, dict):
            step_keys = {str(k).lower() for k in cast(dict[object, object], step)}
            if "action" in step_keys or "selector" in step_keys:
                return True
    return False


def _validate_qamesh_yaml_test_suite(resolved_target: Path, *, rel: Path) -> None:
    rel_parts = [p.lower() for p in rel.parts]
    if len(rel_parts) < 2 or rel_parts[0] not in _HEALING_YAML_ALLOWED_TOP_DIRS:
        allowed_str = ", ".join(sorted(_HEALING_YAML_ALLOWED_TOP_DIRS))
        raise ValueError(
            f"Refusing to patch YAML file outside supported test directories "
            f"({allowed_str}): '{rel}'."
        )
    try:
        parsed = yaml.safe_load(resolved_target.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"Unable to parse YAML healing target '{rel}': {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError(f"Refusing to patch non-mapping YAML file '{rel}'.")

    raw_dict = cast(dict[object, object], parsed)
    lower_keys = {str(k).lower(): v for k, v in raw_dict.items()}
    blocked = sorted(key for key in lower_keys if key in _DISALLOWED_MANIFEST_YAML_KEYS)
    if blocked:
        raise ValueError(
            f"Refusing to patch configuration/manifest YAML '{rel}' "
            f"(disallowed keys: {', '.join(blocked)})."
        )
    if "on" in lower_keys and isinstance(lower_keys["on"], (dict, list)):
        raise ValueError(f"Refusing to patch CI workflow YAML file '{rel}'.")

    scenarios = lower_keys.get("scenarios")
    if isinstance(scenarios, list) and scenarios:
        for item in cast(list[object], scenarios):
            if not isinstance(item, dict):
                continue
            item_keys = {str(k).lower(): v for k, v in cast(dict[object, object], item).items()}
            if _has_qamesh_step_items(item_keys.get("actions")) or _has_qamesh_step_items(
                item_keys.get("steps")
            ):
                return

    if _has_qamesh_step_items(lower_keys.get("actions")) or _has_qamesh_step_items(
        lower_keys.get("steps")
    ):
        return

    raise ValueError(
        f"Refusing to patch non-test YAML file '{rel}': expected a QAMesh scenario/action "
        "test suite ('scenarios' with 'actions'/'steps')."
    )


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
    _assert_no_symlink_components(candidate, resolved_root=resolved_root)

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
    """Confine healing selector patches to existing code tests or QAMesh YAML suites."""
    resolved_root = root_dir.resolve()
    candidate = target_file if target_file.is_absolute() else (resolved_root / target_file)
    _assert_no_symlink_components(candidate, resolved_root=resolved_root)
    resolved_target = candidate.resolve()
    _assert_not_protected_destination(
        resolved_target,
        resolved_root=resolved_root,
        allow_dot_qamesh_generated=False,
    )
    if not resolved_target.is_file():
        raise ValueError(f"Target file for healing patch does not exist: {resolved_target}")

    rel = resolved_target.relative_to(resolved_root)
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
        or "tests" in {p.lower() for p in rel.parts[:-1]}
    )
    if is_test_code:
        return resolved_target

    if resolved_target.suffix.lower() in {".yaml", ".yml"}:
        _validate_qamesh_yaml_test_suite(resolved_target, rel=rel)
        return resolved_target

    raise ValueError(f"Refusing to patch non-test file '{rel}'.")
