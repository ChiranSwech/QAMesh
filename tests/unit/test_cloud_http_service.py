"""HTTP, OIDC session, membership, and audit behavior for the hosted service."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

import anyio
import httpx
import pytest

pytest.importorskip("starlette", reason="install qamesh-cloud[server] for HTTP service tests")

from qamesh_cloud.contracts import RunUploadRequest
from qamesh_cloud.http_service import (
    AuditAction,
    AuditEntry,
    ServiceSettings,
    TenantMembership,
    create_app,
)
from qamesh_cloud.identity import (
    OIDCAuthenticationFailed,
    OIDCProviderUnavailable,
    VerifiedIdentity,
)
from qamesh_cloud.repository_contracts import CredentialProvision, ProjectCredentialPrincipal
from qamesh_cloud.tenant import TenantRole
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

ORG_A = UUID("11111111-1111-4111-8111-111111111111")
ORG_B = UUID("22222222-2222-4222-8222-222222222222")
PROJECT_A = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")


def _settings(**updates: object) -> ServiceSettings:
    values: dict[str, object] = {
        "oidc_issuer": "https://identity.example",
        "oidc_client_id": "qamesh-client",
        "oidc_client_secret": "do-not-log-this-secret",
        "oidc_redirect_uri": "https://qamesh.example/auth/callback",
        "session_secret": "test-secret-value-that-is-longer-than-32-chars",
        "allowed_hosts": ("qamesh.example", "localhost"),
    }
    values.update(updates)
    return ServiceSettings(**values)  # type: ignore[arg-type]


class FakeOIDCProvider:
    def __init__(self, subject: str = "issuer|subject-1") -> None:
        self.subject = subject
        self.redirect_uri: str | None = None
        self.callback_error: Exception | None = None

    async def authorization_redirect(self, request: Request, redirect_uri: str) -> Response:
        self.redirect_uri = redirect_uri
        return RedirectResponse("https://identity.example/authorize?state=fake-state")

    async def authenticate_callback(self, request: Request) -> VerifiedIdentity:
        if self.callback_error is not None:
            raise self.callback_error
        return VerifiedIdentity(self.subject)


class FakeAuthRepository:
    def __init__(self, memberships: Sequence[TenantMembership] = ()) -> None:
        self.memberships = tuple(memberships)
        self.audit: list[AuditEntry] = []
        self.ready = True
        self.fail_audit = False

    def check_ready(self) -> None:
        if not self.ready:
            raise RuntimeError("private database details")

    def active_memberships(self, subject: str) -> Sequence[TenantMembership]:
        return self.memberships

    def append_audit(self, entry: AuditEntry) -> None:
        if self.fail_audit:
            raise RuntimeError("private audit storage details")
        self.audit.append(entry)

    def authenticate_project_credential(self, token: str) -> ProjectCredentialPrincipal | None:
        return None

    def ingest_run(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        upload: RunUploadRequest,
    ) -> bool:
        raise AssertionError("Run ingestion is outside these authentication tests")

    def read_run(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        run_id: str,
    ) -> dict[str, object] | None:
        raise AssertionError("Run reads are outside these authentication tests")

    def create_project_credential(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        display_name: str,
        expires_at: datetime | None,
    ) -> CredentialProvision:
        raise AssertionError("Credential creation is outside these authentication tests")

    def revoke_project_credential(
        self,
        *,
        subject: str,
        organization_id: UUID,
        project_id: UUID,
        credential_id: UUID,
    ) -> bool:
        raise AssertionError("Credential revocation is outside these authentication tests")


def _repo() -> FakeAuthRepository:
    return FakeAuthRepository(
        (
            TenantMembership(ORG_A, TenantRole.MAINTAINER),
            TenantMembership(ORG_B, TenantRole.VIEWER, PROJECT_A),
        )
    )


@pytest.fixture
def server_extra() -> None:
    pytest.importorskip(
        "itsdangerous",
        reason="install qamesh-cloud[server] for HTTP service tests",
    )


async def _client(app: Starlette) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://qamesh.example",
        follow_redirects=False,
    )


def test_liveness_and_readiness_do_not_leak_storage_errors(server_extra: None) -> None:
    async def exercise() -> None:
        repository = _repo()
        app = create_app(_settings(), repository, FakeOIDCProvider())
        async with await _client(app) as client:
            live = await client.get("/health/live")
            ready = await client.get("/health/ready")
            repository.ready = False
            unavailable = await client.get("/health/ready")

        assert live.status_code == 200
        assert live.json() == {"status": "ok"}
        assert ready.status_code == 200
        assert ready.json() == {"status": "ready"}
        assert unavailable.status_code == 503
        assert unavailable.json() == {"status": "not_ready"}
        assert "private database details" not in unavailable.text

    anyio.run(exercise)


def test_login_uses_fixed_callback_and_secure_cookie_rechecks_membership(
    server_extra: None,
) -> None:
    async def exercise() -> None:
        repository = _repo()
        oidc = FakeOIDCProvider()
        app = create_app(_settings(), repository, oidc)
        async with await _client(app) as client:
            login = await client.get("/auth/login")
            callback = await client.get("/auth/callback?code=opaque&state=verified")
            profile = await client.get("/api/me")
            csrf_token = profile.json()["csrf_token"]
            invalid_logout = await client.post(
                "/auth/logout",
                headers={"x-qamesh-csrf": "wrong-token"},
            )
            logout = await client.post("/auth/logout", headers={"x-qamesh-csrf": csrf_token})
            after_logout = await client.get("/api/me")

        assert login.status_code == 307
        assert oidc.redirect_uri == "https://qamesh.example/auth/callback"
        assert callback.status_code == 303
        assert callback.headers["location"] == "/"
        set_cookie = callback.headers["set-cookie"].lower()
        assert "httponly" in set_cookie
        assert "secure" in set_cookie
        assert "samesite=lax" in set_cookie
        assert profile.status_code == 200
        assert profile.headers["cache-control"] == "no-store"
        assert profile.json()["subject"] == "issuer|subject-1"
        assert profile.json()["memberships"] == [
            {"organization_id": str(ORG_A), "project_id": None, "role": "maintainer"},
            {
                "organization_id": str(ORG_B),
                "project_id": str(PROJECT_A),
                "role": "viewer",
            },
        ]
        assert invalid_logout.status_code == 403
        assert logout.status_code == 204
        assert after_logout.status_code == 401
        assert [event.action for event in repository.audit] == [
            AuditAction.LOGIN_SUCCEEDED,
            AuditAction.LOGOUT,
        ]
        assert repository.audit[0].organization_ids == (ORG_A, ORG_B)
        assert "do-not-log-this-secret" not in str(repository.audit)

    anyio.run(exercise)


def test_unknown_or_revoked_membership_never_creates_an_authorized_session(
    server_extra: None,
) -> None:
    async def exercise() -> None:
        repository = FakeAuthRepository()
        app = create_app(_settings(), repository, FakeOIDCProvider())
        async with await _client(app) as client:
            callback = await client.get("/auth/callback?code=opaque&state=verified")
            profile = await client.get("/api/me")

        assert callback.status_code == 403
        assert callback.json() == {"error": "membership_required"}
        assert profile.status_code == 401
        assert [event.action for event in repository.audit] == [AuditAction.LOGIN_DENIED]

        repository = _repo()
        app = create_app(_settings(), repository, FakeOIDCProvider())
        async with await _client(app) as client:
            callback = await client.get("/auth/callback?code=opaque&state=verified")
            repository.memberships = ()
            profile = await client.get("/api/me")

        assert callback.status_code == 303
        assert profile.status_code == 403
        assert profile.json() == {"error": "membership_required"}
        assert repository.audit[-1].action is AuditAction.MEMBERSHIP_REVOKED

    anyio.run(exercise)


def test_oidc_errors_are_generic_and_audit_failure_blocks_session_creation(
    server_extra: None,
) -> None:
    async def exercise() -> None:
        repository = _repo()
        oidc = FakeOIDCProvider()
        oidc.callback_error = OIDCAuthenticationFailed("provider token detail")
        app = create_app(_settings(), repository, oidc)
        async with await _client(app) as client:
            failed_login = await client.get("/auth/callback?error=private_provider_detail")
        assert failed_login.status_code == 401
        assert "provider token detail" not in failed_login.text
        assert "private_provider_detail" not in failed_login.text

        oidc = FakeOIDCProvider()
        oidc.callback_error = OIDCProviderUnavailable("provider outage detail")
        app = create_app(_settings(), _repo(), oidc)
        async with await _client(app) as client:
            unavailable = await client.get("/auth/callback?code=opaque")
        assert unavailable.status_code == 503
        assert "provider outage detail" not in unavailable.text

        repository = _repo()
        repository.fail_audit = True
        app = create_app(_settings(), repository, FakeOIDCProvider())
        async with await _client(app) as client:
            audit_failure = await client.get("/auth/callback?code=opaque&state=verified")
            profile = await client.get("/api/me")
        assert audit_failure.status_code == 503
        assert profile.status_code == 401
        assert "private audit storage details" not in audit_failure.text

    anyio.run(exercise)


def test_trusted_host_and_settings_reject_host_header_and_open_redirect_inputs(
    server_extra: None,
) -> None:
    async def exercise() -> None:
        app = create_app(_settings(), _repo(), FakeOIDCProvider())
        async with await _client(app) as client:
            response = await client.get("/auth/login", headers={"host": "attacker.example"})
        assert response.status_code == 400

    anyio.run(exercise)
    with pytest.raises(ValueError, match="trusted hosts"):
        _settings(oidc_redirect_uri="https://attacker.example/auth/callback")
    with pytest.raises(ValueError, match="same-origin"):
        _settings(post_login_path="//attacker.example/")
    with pytest.raises(ValueError, match="HTTPS"):
        _settings(oidc_issuer="http://identity.example")


def test_service_settings_reject_weak_secrets_and_unbounded_hosts() -> None:
    with pytest.raises(ValueError, match="at least 32"):
        _settings(session_secret="short")
    with pytest.raises(ValueError, match="cannot allow every host"):
        _settings(allowed_hosts=("*",))
    with pytest.raises(ValueError, match="fixed callback route"):
        _settings(oidc_redirect_uri="https://qamesh.example/other")
    with pytest.raises(ValueError, match="only for a local callback"):
        _settings(secure_cookies=False)


def test_settings_load_from_environment_without_defaulting_cookie_security() -> None:
    values = {
        "QAMESH_OIDC_ISSUER": "https://identity.example/tenant",
        "QAMESH_OIDC_CLIENT_ID": "client-id",
        "QAMESH_OIDC_CLIENT_SECRET": "client-secret",
        "QAMESH_OIDC_REDIRECT_URI": "https://qamesh.example/auth/callback",
        "QAMESH_SESSION_SECRET": "test-secret-value-that-is-longer-than-32-chars",
        "QAMESH_ALLOWED_HOSTS": "qamesh.example, api.qamesh.example",
    }

    settings = ServiceSettings.from_env(values)

    assert settings.secure_cookies is True
    assert settings.allowed_hosts == ("qamesh.example", "api.qamesh.example")
    assert settings.oidc_issuer == "https://identity.example/tenant"
    assert values["QAMESH_OIDC_CLIENT_SECRET"] not in repr(settings)
    assert values["QAMESH_SESSION_SECRET"] not in repr(settings)


def test_settings_reject_missing_or_invalid_environment_values() -> None:
    with pytest.raises(ValueError, match="Missing required service settings"):
        ServiceSettings.from_env({})

    values = {
        "QAMESH_OIDC_ISSUER": "https://identity.example",
        "QAMESH_OIDC_CLIENT_ID": "client-id",
        "QAMESH_OIDC_CLIENT_SECRET": "client-secret",
        "QAMESH_OIDC_REDIRECT_URI": "https://qamesh.example/auth/callback",
        "QAMESH_SESSION_SECRET": "test-secret-value-that-is-longer-than-32-chars",
        "QAMESH_ALLOWED_HOSTS": "qamesh.example",
        "QAMESH_SECURE_COOKIES": "sometimes",
    }
    with pytest.raises(ValueError, match="must be true or false"):
        ServiceSettings.from_env(values)
