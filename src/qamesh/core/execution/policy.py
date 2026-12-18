"""Execution policy and permission governance checks for QAMesh."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from typing import Any, cast

from pydantic import Field

from qamesh.core.config.models import PermissionProfile
from qamesh.core.events.schema_v1 import StrictSchemaModel

RESTRICTED_COMMAND_OVERRIDE_KEYS: frozenset[str] = frozenset(
    {
        "ts_command",
        "ts_args",
        "k6_command",
        "k6_binary",
        "k6_args",
        "pa11y_command",
        "pa11y_args",
        "promptfoo_command",
        "promptfoo_args",
        "promptfoo_config",
        "mobilecli_binary",
        "daemon_args",
        "executable_path",
        "pytest_args",
        "playwright_config",
        "mobilewright_config",
        "axe_script_path",
        "inline_script",
        "channel",
        "env",
    }
)


class ExecutionPolicyError(Exception):
    """Raised when an execution request violates ExecutionPolicy constraints."""


class PermissionDeniedError(ExecutionPolicyError):
    """Raised when an operation is blocked by the active PermissionProfile."""


def _find_restricted_keys(value: Any, *, prefix: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        for raw_key, raw_val in mapping.items():
            key_str = str(raw_key)
            norm_key = key_str.lower().replace("-", "_")
            path = f"{prefix}.{key_str}" if prefix else key_str
            if norm_key in RESTRICTED_COMMAND_OVERRIDE_KEYS and raw_val is not None:
                found.append(path)
            else:
                found.extend(_find_restricted_keys(raw_val, prefix=path))
    elif isinstance(value, (list, tuple)):
        seq = cast(list[object] | tuple[object, ...], value)
        for idx, item in enumerate(seq):
            found.extend(_find_restricted_keys(item, prefix=f"{prefix}[{idx}]"))
    return found


class ExecutionPolicy(StrictSchemaModel):
    """Policy governing MCP/runner permission profiles and timeout bounds."""

    permission_profile: PermissionProfile = PermissionProfile.EXECUTE
    default_timeout_seconds: float = Field(default=300.0, gt=0.0)
    max_timeout_seconds: float = Field(default=1800.0, gt=0.0)
    allow_command_overrides: bool = False

    def require_execute(self, operation: str) -> None:
        """Ensure the active permission profile allows running deterministic test suites."""
        if self.permission_profile == PermissionProfile.READ_ONLY:
            raise PermissionDeniedError(
                f"Operation '{operation}' denied under permission profile 'read_only'. "
                "Start the server with profile 'execute' (or 'author') to run tests."
            )

    def require_author(self, operation: str) -> None:
        """Ensure the active permission profile allows authoring/modifying test files."""
        if self.permission_profile != PermissionProfile.AUTHOR:
            raise PermissionDeniedError(
                f"Operation '{operation}' requires permission profile 'author' "
                f"(active: '{self.permission_profile.value}')."
            )

    def validate_options_override(
        self,
        options_override: Mapping[str, Any] | None,
        *,
        operation: str = "options_override",
    ) -> None:
        """Reject arbitrary subprocess/binary overrides via runtime MCP overrides."""
        if options_override is None or self.allow_command_overrides:
            return
        blocked = _find_restricted_keys(options_override)
        if blocked:
            joined = ", ".join(blocked)
            raise PermissionDeniedError(
                f"Operation '{operation}' cannot override command/binary option(s): {joined}. "
                "Configure trusted commands in qamesh.yaml instead."
            )

    def resolve_timeout(self, requested_seconds: float | None) -> float:
        """Validate and clamp a requested timeout against ExecutionPolicy bounds."""
        if requested_seconds is None:
            return min(self.default_timeout_seconds, self.max_timeout_seconds)
        if requested_seconds <= 0:
            raise ExecutionPolicyError("timeout_seconds must be positive")
        return min(requested_seconds, self.max_timeout_seconds)

    @staticmethod
    def validate_url_scheme(
        raw_url: str,
        *,
        allow_ws: bool = False,
        label: str = "url",
    ) -> None:
        """Reject dangerous non-HTTP(S)/WS(S) schemes (such as file:// or javascript:)."""
        trimmed = raw_url.strip()
        if not trimmed or trimmed.startswith("/"):
            return
        parsed = urllib.parse.urlparse(trimmed)
        if not parsed.scheme:
            return
        allowed: set[str] = {"http", "https"}
        if allow_ws:
            allowed.update({"ws", "wss"})
        if parsed.scheme.lower() not in allowed:
            raise ExecutionPolicyError(
                f"Unsafe URL scheme '{parsed.scheme}' rejected for {label}: {raw_url!r}"
            )
