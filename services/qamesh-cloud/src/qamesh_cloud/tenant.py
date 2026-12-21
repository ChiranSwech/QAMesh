"""Tenant and role checks for hosted QAMesh requests."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class TenantRole(StrEnum):
    OWNER = "owner"
    MAINTAINER = "maintainer"
    VIEWER = "viewer"


class TenantPermission(StrEnum):
    ORGANIZATION_MANAGE = "organization:manage"
    MEMBERSHIP_MANAGE = "membership:manage"
    PROJECT_MANAGE = "project:manage"
    RUN_WRITE = "run:write"
    REPORT_READ = "report:read"
    ARTIFACT_READ = "artifact:read"


class TenantAccessDenied(PermissionError):
    """Raised when a principal has no permission or the resource is out of scope."""


_ROLE_PERMISSIONS: dict[TenantRole, frozenset[TenantPermission]] = {
    TenantRole.OWNER: frozenset(TenantPermission),
    TenantRole.MAINTAINER: frozenset(
        {
            TenantPermission.PROJECT_MANAGE,
            TenantPermission.RUN_WRITE,
            TenantPermission.REPORT_READ,
            TenantPermission.ARTIFACT_READ,
        }
    ),
    TenantRole.VIEWER: frozenset({TenantPermission.REPORT_READ, TenantPermission.ARTIFACT_READ}),
}


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Verified identity and fixed tenant scope attached to one authorized request."""

    subject: str
    organization_id: UUID
    role: TenantRole
    project_id: UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.subject, str) or not self.subject.strip():
            raise ValueError("Tenant subject cannot be empty.")
        if not isinstance(self.role, TenantRole):
            try:
                object.__setattr__(self, "role", TenantRole(self.role))
            except (TypeError, ValueError) as exc:
                raise ValueError("Tenant role is not recognized.") from exc
        if not isinstance(self.organization_id, UUID):
            raise ValueError("Tenant organization ID must be a UUID.")
        if self.project_id is not None and not isinstance(self.project_id, UUID):
            raise ValueError("Tenant project ID must be a UUID when provided.")

    def require(self, permission: TenantPermission) -> None:
        """Require a permission for this role without accepting client-supplied scope."""
        if permission not in _ROLE_PERMISSIONS[self.role]:
            raise TenantAccessDenied("The requested operation is not permitted.")
        if self.project_id is not None and permission in {
            TenantPermission.ORGANIZATION_MANAGE,
            TenantPermission.MEMBERSHIP_MANAGE,
        }:
            raise TenantAccessDenied("Organization-wide operations require organization scope.")

    def require_scope(self, organization_id: UUID, project_id: UUID | None = None) -> None:
        """Reject cross-organization and cross-project resource references."""
        if organization_id != self.organization_id:
            raise TenantAccessDenied("The requested resource is outside the authorized scope.")
        if self.project_id is not None and project_id != self.project_id:
            raise TenantAccessDenied("The requested resource is outside the authorized scope.")


def permissions_for(role: TenantRole) -> frozenset[TenantPermission]:
    """Return the immutable permission set assigned to a hosted-service role."""
    if not isinstance(role, TenantRole):
        raise ValueError("Tenant role is not recognized.")
    return _ROLE_PERMISSIONS[role]
