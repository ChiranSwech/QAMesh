"""PostgreSQL auth, audit, and tenant-scoped run ingestion repository."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from qamesh_cloud.contracts import RunUploadRequest
from qamesh_cloud.repository_contracts import (
    AuditAction,
    AuditEntry,
    CredentialProvision,
    ProjectCredentialPrincipal,
    RunConflictError,
    TenantMembership,
)
from qamesh_cloud.tenant import TenantRole

_PROJECT_TOKEN_RE = re.compile(r"^qam_ci_[A-Za-z0-9_-]{32,128}$")


class PostgresRepository:
    """DB-API repository that enters a forced-RLS runtime role on every transaction."""

    def __init__(self, dsn: str, *, connect: Callable[[], Any] | None = None) -> None:
        if not dsn.strip():
            raise ValueError("PostgreSQL connection URL cannot be empty")
        self._dsn = dsn
        self._connect_factory = connect

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> PostgresRepository:
        values = os.environ if environ is None else environ
        dsn = values.get("QAMESH_DATABASE_URL", "")
        if not dsn.strip():
            raise ValueError("QAMESH_DATABASE_URL is required for the hosted service")
        return cls(dsn)

    def _connect(self) -> Any:
        if self._connect_factory is not None:
            return self._connect_factory()
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("Install qamesh-cloud[server] for PostgreSQL support") from exc
        return psycopg.connect(self._dsn)

    @staticmethod
    def _runtime_role(cursor: Any, *, subject: str) -> None:
        cursor.execute("SET LOCAL ROLE qamesh_runtime")
        cursor.execute("SELECT set_config('qamesh.subject', %s, true)", (subject,))

    @classmethod
    def _tenant_scope(
        cls,
        cursor: Any,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
    ) -> None:
        cls._runtime_role(cursor, subject=subject)
        cursor.execute(
            "SELECT set_config('qamesh.organization_id', %s, true), "
            "set_config('qamesh.project_id', %s, true)",
            (str(organization_id), str(project_id)),
        )
        if subject.startswith("credential:"):
            try:
                credential_id = UUID(subject.removeprefix("credential:"))
            except ValueError as exc:
                raise PermissionError("Invalid project credential scope") from exc
            cursor.execute(
                "SELECT set_config('qamesh.credential_id', %s, true)",
                (str(credential_id),),
            )

    def check_ready(self) -> None:
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                self._runtime_role(cursor, subject="health-check")
                cursor.execute("SELECT COALESCE(MAX(version), 0) FROM qamesh_schema_migrations")
                row = cursor.fetchone()
                if not row or int(row[0]) < 1:
                    raise RuntimeError("QAMesh cloud database migrations are not applied")
        finally:
            conn.close()

    def active_memberships(self, subject: str) -> tuple[TenantMembership, ...]:
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                self._runtime_role(cursor, subject=subject)
                cursor.execute(
                    "SELECT organization_id, project_id, role "
                    "FROM qamesh_memberships WHERE subject_id = %s AND active = TRUE "
                    "ORDER BY organization_id, project_id NULLS FIRST",
                    (subject,),
                )
                return tuple(
                    TenantMembership(
                        organization_id=UUID(str(row[0])),
                        project_id=UUID(str(row[1])) if row[1] is not None else None,
                        role=TenantRole(str(row[2])),
                    )
                    for row in cursor.fetchall()
                )
        finally:
            conn.close()

    def authenticate_project_credential(self, token: str) -> ProjectCredentialPrincipal | None:
        if not _PROJECT_TOKEN_RE.fullmatch(token):
            return None
        token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                self._runtime_role(cursor, subject="project-credential-lookup")
                cursor.execute(
                    "SELECT set_config('qamesh.credential_hash', %s, true)",
                    (token_digest,),
                )
                cursor.execute(
                    "SELECT credential_id, organization_id, project_id "
                    "FROM qamesh_project_credentials "
                    "WHERE token_sha256 = %s AND revoked_at IS NULL "
                    "AND (expires_at IS NULL OR expires_at > now())",
                    (token_digest,),
                )
                row = cursor.fetchone()
                if row is None:
                    return None
                return ProjectCredentialPrincipal(
                    credential_id=UUID(str(row[0])),
                    organization_id=UUID(str(row[1])),
                    project_id=UUID(str(row[2])),
                )
        finally:
            conn.close()

    def append_audit(self, entry: AuditEntry) -> None:
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                subject = entry.actor_subject or "anonymous"
                self._runtime_role(cursor, subject=subject)
                cursor.execute(
                    "INSERT INTO qamesh_audit_events "
                    "(action, actor_subject, organization_ids, occurred_at) "
                    "VALUES (%s, %s, %s::jsonb, %s)",
                    (
                        entry.action.value,
                        entry.actor_subject,
                        json.dumps([str(value) for value in entry.organization_ids]),
                        entry.occurred_at,
                    ),
                )
        finally:
            conn.close()

    def ingest_run(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        upload: RunUploadRequest,
    ) -> bool:
        """Store redacted metadata atomically and distinguish replay from conflict."""
        payload = upload.model_dump(mode="json")
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        run_payload = json.dumps(payload["run"], sort_keys=True, separators=(",", ":"))
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                self._tenant_scope(
                    cursor,
                    subject=subject,
                    organization_id=organization_id,
                    project_id=project_id,
                )
                cursor.execute(
                    "INSERT INTO qamesh_runs "
                    "(organization_id, project_id, run_id, payload_sha256, run_payload) "
                    "VALUES (%s, %s, %s, %s, %s::jsonb) "
                    "ON CONFLICT (organization_id, project_id, run_id) DO NOTHING "
                    "RETURNING run_id",
                    (
                        str(organization_id),
                        str(project_id),
                        upload.run.run_id,
                        digest,
                        run_payload,
                    ),
                )
                inserted = cursor.fetchone() is not None
                if not inserted:
                    cursor.execute(
                        "SELECT payload_sha256 FROM qamesh_runs "
                        "WHERE organization_id = %s AND project_id = %s AND run_id = %s",
                        (str(organization_id), str(project_id), upload.run.run_id),
                    )
                    existing = cursor.fetchone()
                    if existing is None:
                        raise PermissionError("Run is outside the active tenant scope")
                    if str(existing[0]) != digest:
                        raise RunConflictError
                    return True

                event_rows = [
                    (
                        str(organization_id),
                        str(project_id),
                        upload.run.run_id,
                        event.event_id,
                        json.dumps(event.model_dump(mode="json"), sort_keys=True),
                    )
                    for event in upload.events
                ]
                if event_rows:
                    cursor.executemany(
                        "INSERT INTO qamesh_events "
                        "(organization_id, project_id, run_id, event_id, event_payload) "
                        "VALUES (%s, %s, %s, %s, %s::jsonb)",
                        event_rows,
                    )
                cursor.execute(
                    "INSERT INTO qamesh_audit_events "
                    "(action, actor_subject, organization_ids, occurred_at) "
                    "VALUES (%s, %s, %s::jsonb, now())",
                    (
                        AuditAction.RUN_UPLOADED.value,
                        subject,
                        json.dumps([str(organization_id)]),
                    ),
                )
                return False
        finally:
            conn.close()

    def read_run(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        run_id: str,
    ) -> dict[str, object] | None:
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                self._tenant_scope(
                    cursor,
                    subject=subject,
                    organization_id=organization_id,
                    project_id=project_id,
                )
                cursor.execute(
                    "SELECT run_payload FROM qamesh_runs "
                    "WHERE organization_id = %s AND project_id = %s AND run_id = %s",
                    (str(organization_id), str(project_id), run_id),
                )
                run_row = cursor.fetchone()
                if run_row is None:
                    return None
                cursor.execute(
                    "SELECT event_payload FROM qamesh_events "
                    "WHERE organization_id = %s AND project_id = %s AND run_id = %s "
                    "ORDER BY event_payload ->> 'started_at', event_id",
                    (str(organization_id), str(project_id), run_id),
                )
                return {"run": run_row[0], "events": [row[0] for row in cursor.fetchall()]}
        finally:
            conn.close()

    def create_project_credential(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        display_name: str,
        expires_at: datetime | None,
    ) -> CredentialProvision:
        if not display_name.strip() or len(display_name.strip()) > 120:
            raise ValueError("Credential display name must contain 1 to 120 characters")
        if expires_at is not None and (expires_at.tzinfo is None or expires_at.utcoffset() is None):
            raise ValueError("Credential expiry must include a timezone")
        if expires_at is not None and expires_at <= datetime.now(UTC):
            raise ValueError("Credential expiry must be in the future")
        token = f"qam_ci_{secrets.token_urlsafe(32)}"
        credential_id = uuid4()
        token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                self._tenant_scope(
                    cursor,
                    subject=subject,
                    organization_id=organization_id,
                    project_id=project_id,
                )
                cursor.execute(
                    "INSERT INTO qamesh_project_credentials "
                    "(credential_id, organization_id, project_id, token_sha256, "
                    "display_name, expires_at) VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        str(credential_id),
                        str(organization_id),
                        str(project_id),
                        token_digest,
                        display_name.strip(),
                        expires_at,
                    ),
                )
                cursor.execute(
                    "INSERT INTO qamesh_audit_events "
                    "(action, actor_subject, organization_ids, occurred_at) "
                    "VALUES (%s, %s, %s::jsonb, now())",
                    (
                        AuditAction.CREDENTIAL_CREATED.value,
                        subject,
                        json.dumps([str(organization_id)]),
                    ),
                )
            return CredentialProvision(credential_id, token, expires_at)
        finally:
            conn.close()

    def revoke_project_credential(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        credential_id: UUID,
    ) -> bool:
        conn = self._connect()
        try:
            with conn, conn.cursor() as cursor:
                self._tenant_scope(
                    cursor,
                    subject=subject,
                    organization_id=organization_id,
                    project_id=project_id,
                )
                cursor.execute(
                    "UPDATE qamesh_project_credentials SET revoked_at = now() "
                    "WHERE credential_id = %s AND organization_id = %s AND project_id = %s "
                    "AND revoked_at IS NULL",
                    (str(credential_id), str(organization_id), str(project_id)),
                )
                changed = cursor.rowcount > 0
                if changed:
                    cursor.execute(
                        "INSERT INTO qamesh_audit_events "
                        "(action, actor_subject, organization_ids, occurred_at) "
                        "VALUES (%s, %s, %s::jsonb, now())",
                        (
                            AuditAction.CREDENTIAL_REVOKED.value,
                            subject,
                            json.dumps([str(organization_id)]),
                        ),
                    )
                return changed
        finally:
            conn.close()
