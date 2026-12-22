"""Storage interfaces and tenant-safe records shared by the HTTP and database layers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from qamesh_cloud.contracts import RunUploadRequest
from qamesh_cloud.tenant import TenantRole


class AuditAction(StrEnum):
    LOGIN_SUCCEEDED = "login_succeeded"
    LOGIN_DENIED = "login_denied"
    MEMBERSHIP_REVOKED = "membership_revoked"
    LOGOUT = "logout"
    RUN_UPLOADED = "run_uploaded"
    CREDENTIAL_CREATED = "credential_created"
    CREDENTIAL_REVOKED = "credential_revoked"


@dataclass(frozen=True, slots=True)
class TenantMembership:
    """An active membership returned by the authoritative membership repository."""

    organization_id: UUID
    role: TenantRole
    project_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ProjectCredentialPrincipal:
    """Verified project-scoped CI credential derived from a stored token digest."""

    credential_id: UUID
    organization_id: UUID
    project_id: UUID

    @property
    def subject(self) -> str:
        return f"credential:{self.credential_id}"


@dataclass(frozen=True, slots=True)
class CredentialProvision:
    """One-time plaintext token returned only at credential creation."""

    credential_id: UUID
    token: str
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Redacted account audit event; it never carries tokens or profile claims."""

    action: AuditAction
    actor_subject: str | None
    occurred_at: datetime
    organization_ids: tuple[UUID, ...] = ()


class RunConflictError(Exception):
    """Raised when a run ID is reused for a different upload payload."""


class AuthRepository(Protocol):
    """Persistence operations required by the authenticated HTTP service."""

    def check_ready(self) -> None: ...

    def active_memberships(self, subject: str) -> Sequence[TenantMembership]: ...

    def append_audit(self, entry: AuditEntry) -> None: ...


class RunIngestionRepository(AuthRepository, Protocol):
    def authenticate_project_credential(self, token: str) -> ProjectCredentialPrincipal | None: ...

    def ingest_run(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        upload: RunUploadRequest,
    ) -> bool: ...

    def read_run(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        run_id: str,
    ) -> dict[str, object] | None: ...

    def create_project_credential(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        display_name: str,
        expires_at: datetime | None,
    ) -> CredentialProvision: ...

    def revoke_project_credential(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        credential_id: UUID,
    ) -> bool: ...
