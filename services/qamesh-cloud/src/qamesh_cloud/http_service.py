"""Hosted QAMesh HTTP service foundation with OIDC sessions and membership checks."""

from __future__ import annotations

import hmac
import os
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from qamesh_cloud.contracts import RunUploadRequest
from qamesh_cloud.identity import (
    OIDCAuthenticationFailed,
    OIDCProvider,
    OIDCProviderUnavailable,
    create_authlib_oidc_provider,
)
from qamesh_cloud.repository_contracts import (
    AuditAction,
    AuditEntry,
    AuthRepository,
    RunConflictError,
    RunIngestionRepository,
    TenantMembership,
)
from qamesh_cloud.tenant import TenantAccessDenied, TenantContext, TenantPermission, TenantRole

_SUBJECT_KEY = "qamesh_subject"
_CSRF_KEY = "qamesh_csrf"
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class CredentialCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=120)
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def _require_timezone(self) -> CredentialCreateRequest:
        if self.expires_at is not None and (
            self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None
        ):
            raise ValueError("Credential expiry must include a timezone")
        if self.expires_at is not None and self.expires_at <= datetime.now(UTC):
            raise ValueError("Credential expiry must be in the future")
        return self


@dataclass(frozen=True, slots=True)
class ServiceSettings:
    """Validated public endpoints and session settings for the hosted HTTP service."""

    oidc_issuer: str
    oidc_client_id: str
    oidc_client_secret: str = field(repr=False)
    oidc_redirect_uri: str
    session_secret: str = field(repr=False)
    allowed_hosts: tuple[str, ...]
    secure_cookies: bool = True
    session_cookie: str = "qamesh_session"
    session_max_age_seconds: int = 3600
    post_login_path: str = "/"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> ServiceSettings:
        """Load required OIDC and cookie settings without echoing secret values."""
        values = os.environ if environ is None else environ
        required = (
            "QAMESH_OIDC_ISSUER",
            "QAMESH_OIDC_CLIENT_ID",
            "QAMESH_OIDC_CLIENT_SECRET",
            "QAMESH_OIDC_REDIRECT_URI",
            "QAMESH_SESSION_SECRET",
            "QAMESH_ALLOWED_HOSTS",
        )
        missing = tuple(name for name in required if not values.get(name, "").strip())
        if missing:
            raise ValueError(f"Missing required service settings: {', '.join(missing)}")

        secure_raw = values.get("QAMESH_SECURE_COOKIES", "true").strip().lower()
        if secure_raw not in {"true", "false"}:
            raise ValueError("QAMESH_SECURE_COOKIES must be true or false.")
        max_age_raw = values.get("QAMESH_SESSION_MAX_AGE_SECONDS", "3600").strip()
        try:
            max_age = int(max_age_raw)
        except ValueError as exc:
            raise ValueError("QAMESH_SESSION_MAX_AGE_SECONDS must be an integer.") from exc

        return cls(
            oidc_issuer=values["QAMESH_OIDC_ISSUER"].strip(),
            oidc_client_id=values["QAMESH_OIDC_CLIENT_ID"].strip(),
            oidc_client_secret=values["QAMESH_OIDC_CLIENT_SECRET"],
            oidc_redirect_uri=values["QAMESH_OIDC_REDIRECT_URI"].strip(),
            session_secret=values["QAMESH_SESSION_SECRET"],
            allowed_hosts=tuple(
                host.strip() for host in values["QAMESH_ALLOWED_HOSTS"].split(",") if host.strip()
            ),
            secure_cookies=secure_raw == "true",
            session_cookie=values.get("QAMESH_SESSION_COOKIE", "qamesh_session").strip(),
            session_max_age_seconds=max_age,
            post_login_path=values.get("QAMESH_POST_LOGIN_PATH", "/").strip(),
        )

    def __post_init__(self) -> None:
        self._validate_https_url(self.oidc_issuer, "OIDC issuer")
        issuer = urlsplit(self.oidc_issuer)
        if issuer.query or issuer.fragment:
            raise ValueError("OIDC issuer cannot contain a query or fragment.")
        self._validate_https_url(
            self.oidc_redirect_uri,
            "OIDC redirect URI",
            allow_local_http=not self.secure_cookies,
        )
        if (
            not isinstance(self.oidc_client_id, str)
            or not self.oidc_client_id.strip()
            or not isinstance(self.oidc_client_secret, str)
            or not self.oidc_client_secret.strip()
        ):
            raise ValueError("OIDC client ID and secret must be configured.")
        if not isinstance(self.session_secret, str) or len(self.session_secret) < 32:
            raise ValueError("Session secret must contain at least 32 characters.")
        if not self.allowed_hosts or any(not host.strip() for host in self.allowed_hosts):
            raise ValueError("At least one trusted host must be configured.")
        if any(host.strip() == "*" for host in self.allowed_hosts):
            raise ValueError("The trusted-host list cannot allow every host.")
        if not _COOKIE_NAME_RE.fullmatch(self.session_cookie):
            raise ValueError("Session cookie name contains unsupported characters.")
        if self.session_max_age_seconds < 60:
            raise ValueError("Session lifetime must be at least 60 seconds.")
        if (
            not self.post_login_path.startswith("/")
            or self.post_login_path.startswith("//")
            or "\\" in self.post_login_path
            or "\r" in self.post_login_path
            or "\n" in self.post_login_path
        ):
            raise ValueError("Post-login path must be a safe same-origin path.")

        callback = urlsplit(self.oidc_redirect_uri)
        if callback.path != "/auth/callback" or callback.query or callback.fragment:
            raise ValueError("OIDC redirect URI must target the fixed callback route.")
        callback_host = callback.hostname
        if callback_host is None or not any(
            self._host_matches(callback_host, allowed) for allowed in self.allowed_hosts
        ):
            raise ValueError("OIDC redirect host must be included in trusted hosts.")
        if not self.secure_cookies and callback_host.lower() not in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise ValueError("Secure cookies can be disabled only for a local callback host.")

    @staticmethod
    def _validate_https_url(
        value: str,
        label: str,
        *,
        allow_local_http: bool = False,
    ) -> None:
        parsed = urlsplit(value)
        local_hosts = {"localhost", "127.0.0.1", "::1"}
        local_http = (
            allow_local_http
            and parsed.scheme == "http"
            and parsed.hostname is not None
            and parsed.hostname.lower() in local_hosts
        )
        if (
            (parsed.scheme != "https" and not local_http)
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(f"{label} must use HTTPS and include a valid host.")
        try:
            _port = parsed.port
        except ValueError as exc:
            raise ValueError(f"{label} must include a valid host and port.") from exc

    @staticmethod
    def _host_matches(host: str, allowed: str) -> bool:
        normalized_host = host.rstrip(".").lower()
        normalized_allowed = allowed.strip().rstrip(".").lower()
        if normalized_allowed == "*":
            return True
        if normalized_allowed.startswith("*."):
            suffix = normalized_allowed[2:]
            return normalized_host.endswith(f".{suffix}") and normalized_host != suffix
        if normalized_allowed.startswith("["):
            normalized_allowed = normalized_allowed[1:].split("]", maxsplit=1)[0]
        elif normalized_allowed.count(":") == 1:
            normalized_allowed = normalized_allowed.split(":", maxsplit=1)[0]
        return normalized_host == normalized_allowed


def _membership_json(membership: TenantMembership) -> dict[str, str | None]:
    return {
        "organization_id": str(membership.organization_id),
        "project_id": str(membership.project_id) if membership.project_id else None,
        "role": membership.role.value,
    }


def _audit_entry(
    action: AuditAction,
    subject: str | None,
    memberships: Sequence[TenantMembership] = (),
) -> AuditEntry:
    return AuditEntry(
        action=action,
        actor_subject=subject,
        occurred_at=datetime.now(UTC),
        organization_ids=tuple(sorted({m.organization_id for m in memberships}, key=str)),
    )


def create_app(
    settings: ServiceSettings,
    repository: RunIngestionRepository,
    oidc_provider: OIDCProvider | None = None,
) -> Starlette:
    """Create an ASGI app with fixed OIDC callback, secure sessions, and live membership checks."""
    try:
        from starlette.middleware.sessions import SessionMiddleware
    except ImportError as exc:
        raise RuntimeError(
            "Install qamesh-cloud[server] to enable signed browser sessions."
        ) from exc

    oidc = oidc_provider or create_authlib_oidc_provider(
        issuer=settings.oidc_issuer,
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
    )

    async def liveness(_: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def readiness(_: Request) -> Response:
        try:
            await run_in_threadpool(repository.check_ready)
        except Exception:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return JSONResponse({"status": "ready"})

    async def login(request: Request) -> Response:
        try:
            return await oidc.authorization_redirect(request, settings.oidc_redirect_uri)
        except OIDCProviderUnavailable:
            return JSONResponse({"error": "identity_provider_unavailable"}, status_code=503)
        except Exception:
            return JSONResponse({"error": "identity_provider_unavailable"}, status_code=503)

    async def callback(request: Request) -> Response:
        try:
            identity = await oidc.authenticate_callback(request)
        except OIDCAuthenticationFailed:
            if not await _append_audit(repository, _audit_entry(AuditAction.LOGIN_DENIED, None)):
                return JSONResponse({"error": "service_unavailable"}, status_code=503)
            request.session.clear()
            return JSONResponse({"error": "login_failed"}, status_code=401)
        except OIDCProviderUnavailable:
            return JSONResponse({"error": "identity_provider_unavailable"}, status_code=503)
        except Exception:
            return JSONResponse({"error": "identity_provider_unavailable"}, status_code=503)

        try:
            memberships = tuple(
                await run_in_threadpool(repository.active_memberships, identity.subject)
            )
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)

        if not memberships:
            if not await _append_audit(
                repository,
                _audit_entry(AuditAction.LOGIN_DENIED, identity.subject),
            ):
                return JSONResponse({"error": "service_unavailable"}, status_code=503)
            request.session.clear()
            return JSONResponse({"error": "membership_required"}, status_code=403)

        if not await _append_audit(
            repository,
            _audit_entry(AuditAction.LOGIN_SUCCEEDED, identity.subject, memberships),
        ):
            request.session.clear()
            return JSONResponse({"error": "service_unavailable"}, status_code=503)

        request.session.clear()
        request.session[_SUBJECT_KEY] = identity.subject
        request.session[_CSRF_KEY] = secrets.token_urlsafe(32)
        return RedirectResponse(settings.post_login_path, status_code=303)

    async def current_user(request: Request) -> Response:
        subject = request.session.get(_SUBJECT_KEY)
        csrf_token = request.session.get(_CSRF_KEY)
        if not isinstance(subject, str) or not subject.strip():
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not isinstance(csrf_token, str):
            request.session.clear()
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        try:
            memberships = tuple(await run_in_threadpool(repository.active_memberships, subject))
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        if not memberships:
            request.session.clear()
            if not await _append_audit(
                repository,
                _audit_entry(AuditAction.MEMBERSHIP_REVOKED, subject),
            ):
                return JSONResponse({"error": "service_unavailable"}, status_code=503)
            return JSONResponse({"error": "membership_required"}, status_code=403)
        return JSONResponse(
            {
                "subject": subject,
                "memberships": [_membership_json(item) for item in memberships],
                "csrf_token": csrf_token,
            },
            headers={"Cache-Control": "no-store"},
        )

    async def logout(request: Request) -> Response:
        subject = request.session.get(_SUBJECT_KEY)
        expected = request.session.get(_CSRF_KEY)
        provided = request.headers.get("x-qamesh-csrf", "")
        if not isinstance(subject, str) or not isinstance(expected, str):
            request.session.clear()
            return Response(status_code=204)
        if not hmac.compare_digest(expected, provided):
            return JSONResponse({"error": "csrf_validation_failed"}, status_code=403)

        request.session.clear()
        try:
            memberships = tuple(await run_in_threadpool(repository.active_memberships, subject))
        except Exception:
            memberships = ()
        if not await _append_audit(
            repository,
            _audit_entry(AuditAction.LOGOUT, subject, memberships),
        ):
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        return Response(status_code=204)

    async def ingest_run(request: Request) -> Response:
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Bearer qam_ci_"):
            token = authorization.removeprefix("Bearer ")
            try:
                credential = await run_in_threadpool(
                    repository.authenticate_project_credential,
                    token,
                )
            except Exception:
                return JSONResponse({"error": "service_unavailable"}, status_code=503)
            if credential is None:
                return JSONResponse(
                    {"error": "invalid_project_credential"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            subject = credential.subject
            organization_id = credential.organization_id
            project_id = credential.project_id
            membership = TenantMembership(
                credential.organization_id,
                TenantRole.MAINTAINER,
                credential.project_id,
            )
        else:
            subject = request.session.get(_SUBJECT_KEY)
            expected_csrf = request.session.get(_CSRF_KEY)
            if (
                not isinstance(subject, str)
                or not subject.strip()
                or not isinstance(expected_csrf, str)
            ):
                return JSONResponse({"error": "authentication_required"}, status_code=401)
            if not hmac.compare_digest(expected_csrf, request.headers.get("x-qamesh-csrf", "")):
                return JSONResponse({"error": "csrf_validation_failed"}, status_code=403)
            try:
                organization_id = UUID(request.headers.get("x-qamesh-organization", ""))
                project_id = UUID(request.headers.get("x-qamesh-project", ""))
            except ValueError:
                return JSONResponse({"error": "tenant_scope_required"}, status_code=400)

            try:
                memberships = tuple(await run_in_threadpool(repository.active_memberships, subject))
            except Exception:
                return JSONResponse({"error": "service_unavailable"}, status_code=503)
            membership = next(
                (
                    item
                    for item in memberships
                    if item.organization_id == organization_id
                    and (item.project_id is None or item.project_id == project_id)
                ),
                None,
            )
            if membership is None:
                return JSONResponse({"error": "tenant_access_denied"}, status_code=403)
        try:
            TenantContext(subject, organization_id, membership.role, project_id).require(
                TenantPermission.RUN_WRITE
            )
        except TenantAccessDenied:
            return JSONResponse({"error": "tenant_access_denied"}, status_code=403)

        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > 10 * 1024 * 1024:
                    return JSONResponse({"error": "upload_too_large"}, status_code=413)
            except ValueError:
                return JSONResponse({"error": "invalid_content_length"}, status_code=400)
        chunks: list[bytes] = []
        total_size = 0
        async for chunk in request.stream():
            total_size += len(chunk)
            if total_size > 10 * 1024 * 1024:
                return JSONResponse({"error": "upload_too_large"}, status_code=413)
            chunks.append(chunk)
        try:
            upload = RunUploadRequest.model_validate_json(b"".join(chunks))
        except Exception:
            return JSONResponse({"error": "invalid_run_upload"}, status_code=422)
        try:
            replayed = await run_in_threadpool(
                repository.ingest_run,
                subject=subject,
                organization_id=organization_id,
                project_id=project_id,
                upload=upload,
            )
        except RunConflictError:
            return JSONResponse({"error": "run_id_conflict"}, status_code=409)
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        return JSONResponse(
            {"run_id": upload.run.run_id, "replayed": replayed},
            status_code=200 if replayed else 201,
            headers={"Cache-Control": "no-store"},
        )

    async def read_run(request: Request) -> Response:
        subject = request.session.get(_SUBJECT_KEY)
        if not isinstance(subject, str) or not subject.strip():
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        try:
            organization_id = UUID(request.headers.get("x-qamesh-organization", ""))
            path_project = request.path_params["project_id"]
            project_id = path_project if isinstance(path_project, UUID) else UUID(str(path_project))
        except (ValueError, TypeError):
            return JSONResponse({"error": "tenant_scope_required"}, status_code=400)
        try:
            memberships = tuple(await run_in_threadpool(repository.active_memberships, subject))
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        membership = next(
            (
                item
                for item in memberships
                if item.organization_id == organization_id
                and (item.project_id is None or item.project_id == project_id)
            ),
            None,
        )
        if membership is None:
            return JSONResponse({"error": "tenant_access_denied"}, status_code=403)
        try:
            TenantContext(subject, organization_id, membership.role, project_id).require(
                TenantPermission.REPORT_READ
            )
            payload = await run_in_threadpool(
                repository.read_run,
                subject=subject,
                organization_id=organization_id,
                project_id=project_id,
                run_id=str(request.path_params["run_id"]),
            )
        except TenantAccessDenied:
            return JSONResponse({"error": "tenant_access_denied"}, status_code=403)
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        if payload is None:
            return JSONResponse({"error": "run_not_found"}, status_code=404)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    async def create_project_credential(request: Request) -> Response:
        subject = request.session.get(_SUBJECT_KEY)
        expected_csrf = request.session.get(_CSRF_KEY)
        if not isinstance(subject, str) or not isinstance(expected_csrf, str):
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not hmac.compare_digest(expected_csrf, request.headers.get("x-qamesh-csrf", "")):
            return JSONResponse({"error": "csrf_validation_failed"}, status_code=403)
        try:
            organization_id = UUID(request.headers.get("x-qamesh-organization", ""))
            path_project = request.path_params["project_id"]
            project_id = path_project if isinstance(path_project, UUID) else UUID(str(path_project))
            raw_body = bytearray()
            async for chunk in request.stream():
                raw_body.extend(chunk)
                if len(raw_body) > 4096:
                    return JSONResponse({"error": "request_too_large"}, status_code=413)
            body = CredentialCreateRequest.model_validate_json(bytes(raw_body))
        except ValueError:
            return JSONResponse({"error": "invalid_credential_request"}, status_code=400)
        except Exception:
            return JSONResponse({"error": "invalid_credential_request"}, status_code=422)
        try:
            memberships = tuple(await run_in_threadpool(repository.active_memberships, subject))
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        membership = next(
            (
                item
                for item in memberships
                if item.organization_id == organization_id
                and (item.project_id is None or item.project_id == project_id)
            ),
            None,
        )
        if membership is None:
            return JSONResponse({"error": "tenant_access_denied"}, status_code=403)
        try:
            TenantContext(subject, organization_id, membership.role, project_id).require(
                TenantPermission.PROJECT_MANAGE
            )
            provision = await run_in_threadpool(
                repository.create_project_credential,
                subject=subject,
                organization_id=organization_id,
                project_id=project_id,
                display_name=body.display_name,
                expires_at=body.expires_at,
            )
        except TenantAccessDenied:
            return JSONResponse({"error": "tenant_access_denied"}, status_code=403)
        except ValueError:
            return JSONResponse({"error": "invalid_credential_request"}, status_code=400)
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        return JSONResponse(
            {
                "credential_id": str(provision.credential_id),
                "token": provision.token,
                "expires_at": provision.expires_at.isoformat() if provision.expires_at else None,
                "warning": "Store this token now; it cannot be retrieved again.",
            },
            status_code=201,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    async def revoke_project_credential(request: Request) -> Response:
        subject = request.session.get(_SUBJECT_KEY)
        expected_csrf = request.session.get(_CSRF_KEY)
        if not isinstance(subject, str) or not isinstance(expected_csrf, str):
            return JSONResponse({"error": "authentication_required"}, status_code=401)
        if not hmac.compare_digest(expected_csrf, request.headers.get("x-qamesh-csrf", "")):
            return JSONResponse({"error": "csrf_validation_failed"}, status_code=403)
        try:
            organization_id = UUID(request.headers.get("x-qamesh-organization", ""))
            path_project = request.path_params["project_id"]
            path_credential = request.path_params["credential_id"]
            project_id = path_project if isinstance(path_project, UUID) else UUID(str(path_project))
            credential_id = (
                path_credential if isinstance(path_credential, UUID) else UUID(str(path_credential))
            )
        except (ValueError, TypeError):
            return JSONResponse({"error": "invalid_credential_request"}, status_code=400)
        try:
            memberships = tuple(await run_in_threadpool(repository.active_memberships, subject))
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        membership = next(
            (
                item
                for item in memberships
                if item.organization_id == organization_id
                and (item.project_id is None or item.project_id == project_id)
            ),
            None,
        )
        if membership is None:
            return JSONResponse({"error": "tenant_access_denied"}, status_code=403)
        try:
            TenantContext(subject, organization_id, membership.role, project_id).require(
                TenantPermission.PROJECT_MANAGE
            )
            revoked = await run_in_threadpool(
                repository.revoke_project_credential,
                subject=subject,
                organization_id=organization_id,
                project_id=project_id,
                credential_id=credential_id,
            )
        except TenantAccessDenied:
            return JSONResponse({"error": "tenant_access_denied"}, status_code=403)
        except Exception:
            return JSONResponse({"error": "service_unavailable"}, status_code=503)
        if not revoked:
            return JSONResponse({"error": "credential_not_found"}, status_code=404)
        return Response(status_code=204)

    routes = [
        Route("/health/live", liveness, methods=["GET"], name="health_live"),
        Route("/health/ready", readiness, methods=["GET"], name="health_ready"),
        Route("/auth/login", login, methods=["GET"], name="auth_login"),
        Route("/auth/callback", callback, methods=["GET"], name="auth_callback"),
        Route("/auth/logout", logout, methods=["POST"], name="auth_logout"),
        Route("/api/me", current_user, methods=["GET"], name="current_user"),
        Route("/api/v1/runs", ingest_run, methods=["POST"], name="run_ingest"),
        Route(
            "/api/v1/projects/{project_id:uuid}/runs/{run_id}",
            read_run,
            methods=["GET"],
            name="project_run_read",
        ),
        Route(
            "/api/v1/projects/{project_id:uuid}/credentials",
            create_project_credential,
            methods=["POST"],
            name="project_credential_create",
        ),
        Route(
            "/api/v1/projects/{project_id:uuid}/credentials/{credential_id:uuid}",
            revoke_project_credential,
            methods=["DELETE"],
            name="project_credential_revoke",
        ),
    ]
    middleware = [
        Middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts)),
        Middleware(
            SessionMiddleware,
            secret_key=settings.session_secret,
            session_cookie=settings.session_cookie,
            max_age=settings.session_max_age_seconds,
            same_site="lax",
            https_only=settings.secure_cookies,
        ),
    ]
    return Starlette(routes=routes, middleware=middleware)


async def _append_audit(repository: AuthRepository, entry: AuditEntry) -> bool:
    try:
        await run_in_threadpool(repository.append_audit, entry)
    except Exception:
        return False
    return True
