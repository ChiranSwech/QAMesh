"""Forced-RLS tests for the hosted repository using a non-owner application login."""

from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from qamesh.core.events import EventSchemaV1, EventStatus, LayerType, RunRecord, RunStatus
from qamesh.core.events.schema_v1 import new_trace_id

ADMIN_DSN = os.environ.get("QAMESH_TEST_POSTGRES_ADMIN_DSN")
RUNTIME_DSN = os.environ.get("QAMESH_TEST_POSTGRES_RUNTIME_DSN")
pytestmark = pytest.mark.skipif(
    not ADMIN_DSN or not RUNTIME_DSN,
    reason="configure a temporary PostgreSQL admin and runtime-role database",
)


@pytest.fixture(scope="module")
def postgres_repositories():
    if ADMIN_DSN is None or RUNTIME_DSN is None:
        pytest.skip("configure a temporary PostgreSQL admin and runtime-role database")
    psycopg = pytest.importorskip("psycopg", reason="install qamesh-cloud[server]")
    from qamesh_cloud.postgres_repository import PostgresRepository

    migration_path = (
        Path(__file__).resolve().parents[2]
        / "services"
        / "qamesh-cloud"
        / "migrations"
        / "001_tenant_ingestion.sql"
    )
    with psycopg.connect(ADMIN_DSN, autocommit=True) as connection:
        connection.execute(migration_path.read_text(encoding="utf-8"))
        connection.execute(
            "DO $$ BEGIN "
            "CREATE ROLE qamesh_test_runtime LOGIN NOSUPERUSER NOCREATEDB "
            "NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD 'qamesh-integration-only'; "
            "EXCEPTION WHEN duplicate_object THEN "
            "ALTER ROLE qamesh_test_runtime LOGIN NOSUPERUSER NOCREATEDB "
            "NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD 'qamesh-integration-only'; "
            "END $$"
        )
        connection.execute("GRANT qamesh_runtime TO qamesh_test_runtime")
        connection.execute("GRANT USAGE ON SCHEMA public TO qamesh_runtime")
    return PostgresRepository(RUNTIME_DSN), ADMIN_DSN


def _upload(run_id: str, trace_id: str, test_case: str = "test_pg_run"):
    from qamesh_cloud.contracts import prepare_run_upload

    started = datetime.now(UTC)
    run = RunRecord(
        run_id=run_id,
        project_name="postgres-integration",
        environment="test",
        engines=["dummy"],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        started_at=started,
        ended_at=started + timedelta(milliseconds=10),
        total_events=1,
        passed_events=1,
    )
    event = EventSchemaV1(
        run_id=run_id,
        trace_id=trace_id,
        engine_name="dummy",
        layer=LayerType.CORE,
        suite_name="postgres-integration",
        test_case=test_case,
        status=EventStatus.PASSED,
        started_at=started,
        ended_at=started + timedelta(milliseconds=1),
        duration_ms=1,
    )
    return prepare_run_upload(run, [event])


def test_runtime_role_enforces_tenant_scope_replay_audit_and_revocation(
    postgres_repositories,
) -> None:
    psycopg = pytest.importorskip("psycopg")
    from qamesh_cloud.repository_contracts import AuditAction, RunConflictError
    from qamesh_cloud.tenant import TenantRole

    repository, admin_dsn = postgres_repositories
    org_a, project_a, org_b, project_b = (uuid4() for _ in range(4))
    owner = f"owner-{uuid4()}"
    viewer = f"viewer-{uuid4()}"

    with psycopg.connect(RUNTIME_DSN) as connection, connection.transaction():
        connection.execute("SET LOCAL ROLE qamesh_runtime")
        assert connection.execute("SELECT run_id FROM qamesh_runs").fetchall() == []
    with psycopg.connect(RUNTIME_DSN) as connection, connection.transaction():
        connection.execute("SET LOCAL ROLE qamesh_runtime")
        connection.execute("SELECT set_config('qamesh.organization_id', 'invalid-tenant', true)")
        connection.execute("SELECT set_config('qamesh.project_id', %s, true)", (str(uuid4()),))
        with pytest.raises(psycopg.errors.InvalidTextRepresentation), connection.transaction():
            connection.execute("SELECT run_id FROM qamesh_runs").fetchall()

    with psycopg.connect(admin_dsn) as connection:
        connection.execute(
            "INSERT INTO qamesh_organizations (organization_id, display_name) "
            "VALUES (%s, %s), (%s, %s)",
            (org_a, "Integration A", org_b, "Integration B"),
        )
        connection.execute(
            "INSERT INTO qamesh_projects (organization_id, project_id, display_name) "
            "VALUES (%s, %s, %s), (%s, %s, %s)",
            (org_a, project_a, "Project A", org_b, project_b, "Project B"),
        )
        connection.execute(
            "INSERT INTO qamesh_memberships (organization_id, project_id, subject_id, role) "
            "VALUES (%s, NULL, %s, 'owner'), (%s, %s, %s, 'viewer')",
            (org_a, owner, org_b, project_b, viewer),
        )

    memberships = repository.active_memberships(owner)
    assert len(memberships) == 1
    assert memberships[0].role is TenantRole.OWNER
    with pytest.raises(ValueError, match="future"):
        repository.create_project_credential(
            subject=owner,
            organization_id=org_a,
            project_id=project_a,
            display_name="expired token",
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    credential = repository.create_project_credential(
        subject=owner,
        organization_id=org_a,
        project_id=project_a,
        display_name="integration token",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    principal = repository.authenticate_project_credential(credential.token)
    assert principal is not None
    assert principal.organization_id == org_a
    assert principal.project_id == project_a

    trace_id = new_trace_id()
    run_id = f"pg-{uuid4()}"
    upload = _upload(run_id, trace_id)
    assert (
        repository.ingest_run(
            subject=principal.subject,
            organization_id=org_a,
            project_id=project_a,
            upload=upload,
        )
        is False
    )
    assert (
        repository.ingest_run(
            subject=principal.subject,
            organization_id=org_a,
            project_id=project_a,
            upload=upload,
        )
        is True
    )
    concurrent_upload = _upload(f"pg-race-{uuid4()}", new_trace_id())
    with ThreadPoolExecutor(max_workers=2) as executor:
        concurrent_results = list(
            executor.map(
                lambda _: repository.ingest_run(
                    subject=principal.subject,
                    organization_id=org_a,
                    project_id=project_a,
                    upload=concurrent_upload,
                ),
                range(2),
            )
        )
    assert sorted(concurrent_results) == [False, True]
    with pytest.raises(RunConflictError):
        repository.ingest_run(
            subject=principal.subject,
            organization_id=org_a,
            project_id=project_a,
            upload=_upload(run_id, trace_id, "changed-test-case"),
        )

    assert (
        repository.read_run(
            subject=owner,
            organization_id=org_a,
            project_id=project_a,
            run_id=run_id,
        )
        is not None
    )
    assert (
        repository.read_run(
            subject=viewer,
            organization_id=org_a,
            project_id=project_a,
            run_id=run_id,
        )
        is None
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        repository.ingest_run(
            subject=principal.subject,
            organization_id=org_b,
            project_id=project_b,
            upload=_upload(f"cross-{uuid4()}", new_trace_id()),
        )

    assert (
        repository.revoke_project_credential(
            subject=owner,
            organization_id=org_a,
            project_id=project_a,
            credential_id=credential.credential_id,
        )
        is True
    )
    assert repository.authenticate_project_credential(credential.token) is None

    token_digest = hashlib.sha256(credential.token.encode()).hexdigest()
    with psycopg.connect(admin_dsn) as connection:
        connection.execute(
            "SELECT action FROM qamesh_audit_events WHERE actor_subject IN (%s, %s)",
            (owner, principal.subject),
        )
        actions = [row[0] for row in connection.fetchall()]
        assert actions.count(AuditAction.CREDENTIAL_CREATED.value) == 1
        assert actions.count(AuditAction.RUN_UPLOADED.value) == 2
        assert actions.count(AuditAction.CREDENTIAL_REVOKED.value) == 1
        connection.execute(
            "SELECT token_sha256 FROM qamesh_project_credentials WHERE credential_id = %s",
            (credential.credential_id,),
        )
        assert connection.fetchone()[0].strip() == token_digest
        connection.execute(
            "SELECT relname, relforcerowsecurity FROM pg_class "
            "WHERE relname IN ('qamesh_memberships', 'qamesh_project_credentials', "
            "'qamesh_runs', 'qamesh_events')"
        )
        assert all(row[1] for row in connection.fetchall())
        connection.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'qamesh_runtime'"
        )
        role_flags = connection.fetchone()
        assert role_flags == (False, False)
