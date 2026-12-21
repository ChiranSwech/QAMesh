"""Hosted QAMesh tenant-scope and role authorization contracts."""

from __future__ import annotations

from uuid import UUID

import pytest
from qamesh_cloud.tenant import (
    TenantAccessDenied,
    TenantContext,
    TenantPermission,
    TenantRole,
    permissions_for,
)

ORG_A = UUID("11111111-1111-4111-8111-111111111111")
ORG_B = UUID("22222222-2222-4222-8222-222222222222")
PROJECT_A = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
PROJECT_B = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def test_owner_can_manage_org_and_read_or_write_project_data() -> None:
    context = TenantContext("oidc|owner", ORG_A, TenantRole.OWNER)

    for permission in TenantPermission:
        context.require(permission)
    context.require_scope(ORG_A, PROJECT_A)


def test_maintainer_can_manage_projects_and_upload_runs_but_not_memberships() -> None:
    context = TenantContext("oidc|maintainer", ORG_A, TenantRole.MAINTAINER)

    context.require(TenantPermission.PROJECT_MANAGE)
    context.require(TenantPermission.RUN_WRITE)
    context.require(TenantPermission.REPORT_READ)
    with pytest.raises(TenantAccessDenied):
        context.require(TenantPermission.MEMBERSHIP_MANAGE)


def test_viewer_has_read_only_project_access() -> None:
    context = TenantContext("oidc|viewer", ORG_A, TenantRole.VIEWER, PROJECT_A)

    context.require(TenantPermission.REPORT_READ)
    context.require(TenantPermission.ARTIFACT_READ)
    context.require_scope(ORG_A, PROJECT_A)
    with pytest.raises(TenantAccessDenied):
        context.require(TenantPermission.RUN_WRITE)


@pytest.mark.parametrize(
    ("context", "organization_id", "project_id"),
    [
        (TenantContext("oidc|viewer", ORG_A, TenantRole.VIEWER), ORG_B, PROJECT_A),
        (TenantContext("ci-token", ORG_A, TenantRole.MAINTAINER, PROJECT_A), ORG_A, PROJECT_B),
        (TenantContext("ci-token", ORG_A, TenantRole.MAINTAINER, PROJECT_A), ORG_A, None),
    ],
)
def test_project_and_organization_scope_are_enforced(
    context: TenantContext,
    organization_id: UUID,
    project_id: UUID | None,
) -> None:
    with pytest.raises(TenantAccessDenied):
        context.require_scope(organization_id, project_id)


def test_project_scoped_credential_cannot_manage_organization_memberships() -> None:
    context = TenantContext("ci-token", ORG_A, TenantRole.OWNER, PROJECT_A)

    with pytest.raises(TenantAccessDenied):
        context.require(TenantPermission.MEMBERSHIP_MANAGE)
    with pytest.raises(TenantAccessDenied):
        context.require(TenantPermission.ORGANIZATION_MANAGE)


def test_permission_sets_are_immutable_and_role_specific() -> None:
    viewer = permissions_for(TenantRole.VIEWER)
    assert viewer == frozenset({TenantPermission.REPORT_READ, TenantPermission.ARTIFACT_READ})
    with pytest.raises(AttributeError):
        viewer.add(TenantPermission.RUN_WRITE)  # type: ignore[attr-defined]


def test_empty_identity_subject_is_rejected() -> None:
    with pytest.raises(ValueError, match="subject cannot be empty"):
        TenantContext("  ", ORG_A, TenantRole.VIEWER)


@pytest.mark.parametrize("subject", [None, 1, "  "])
def test_invalid_identity_subject_is_rejected(subject: object) -> None:
    with pytest.raises(ValueError, match="subject cannot be empty"):
        TenantContext(subject, ORG_A, TenantRole.VIEWER)  # type: ignore[arg-type]


@pytest.mark.parametrize("role", ["unknown", None])
def test_unknown_roles_are_rejected(role: object) -> None:
    with pytest.raises(ValueError, match="role is not recognized"):
        TenantContext("oidc|user", ORG_A, role)  # type: ignore[arg-type]


def test_string_role_is_normalized_to_known_enum() -> None:
    context = TenantContext("oidc|user", ORG_A, "viewer")  # type: ignore[arg-type]

    assert context.role is TenantRole.VIEWER


def test_invalid_tenant_identifiers_are_rejected() -> None:
    with pytest.raises(ValueError, match="organization ID must be a UUID"):
        TenantContext("oidc|user", "organization", TenantRole.VIEWER)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="project ID must be a UUID"):
        TenantContext("oidc|user", ORG_A, TenantRole.VIEWER, "project")  # type: ignore[arg-type]


def test_unknown_permission_is_denied_without_leaking_scope_details() -> None:
    context = TenantContext("oidc|user", ORG_A, TenantRole.VIEWER)

    with pytest.raises(TenantAccessDenied, match="operation is not permitted"):
        context.require("organization:superuser")  # type: ignore[arg-type]


def test_permissions_for_rejects_unknown_role() -> None:
    with pytest.raises(ValueError, match="role is not recognized"):
        permissions_for("superuser")  # type: ignore[arg-type]
