"""Execution policy and permission governance checks for QAMesh."""

from __future__ import annotations

from pydantic import Field

from qamesh.core.config.models import PermissionProfile
from qamesh.core.events.schema_v1 import StrictSchemaModel


class ExecutionPolicyError(Exception):
    """Raised when an execution request violates ExecutionPolicy constraints."""


class PermissionDeniedError(ExecutionPolicyError):
    """Raised when an operation is blocked by the active PermissionProfile."""


class ExecutionPolicy(StrictSchemaModel):
    """Policy governing MCP/runner permission profiles and timeout bounds."""

    permission_profile: PermissionProfile = PermissionProfile.EXECUTE
    default_timeout_seconds: float = Field(default=300.0, gt=0.0)
    max_timeout_seconds: float = Field(default=1800.0, gt=0.0)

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

    def resolve_timeout(self, requested_seconds: float | None) -> float:
        """Validate and clamp a requested timeout against ExecutionPolicy bounds."""
        if requested_seconds is None:
            return min(self.default_timeout_seconds, self.max_timeout_seconds)
        if requested_seconds <= 0:
            raise ExecutionPolicyError("timeout_seconds must be positive")
        return min(requested_seconds, self.max_timeout_seconds)
