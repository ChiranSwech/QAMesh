"""Identity-provider boundary for hosted-service browser authentication."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from starlette.requests import Request
from starlette.responses import Response


class OIDCAuthenticationFailed(Exception):
    """Raised when an OIDC callback is invalid or the identity token is rejected."""


class OIDCProviderUnavailable(Exception):
    """Raised when the configured identity provider cannot complete the exchange."""


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    """Minimal identity claims accepted after OIDC token validation."""

    subject: str

    def __post_init__(self) -> None:
        if not isinstance(self.subject, str) or not self.subject.strip():
            raise ValueError("OIDC subject cannot be empty.")


class OIDCProvider(Protocol):
    """OIDC operations required by the browser login routes."""

    async def authorization_redirect(self, request: Request, redirect_uri: str) -> Response:
        """Start the authorization-code flow and persist state in the signed session."""
        ...

    async def authenticate_callback(self, request: Request) -> VerifiedIdentity:
        """Validate callback state and OIDC tokens, returning the verified subject only."""
        ...


class AuthlibOIDCProvider:
    """Authlib Starlette client adapter; tokens are deliberately discarded after validation."""

    def __init__(
        self,
        client: Any,
        oauth_error_type: type[Exception],
        expected_issuer: str,
    ) -> None:
        self._client = client
        self._oauth_error_type = oauth_error_type
        self._expected_issuer = expected_issuer

    async def authorization_redirect(self, request: Request, redirect_uri: str) -> Response:
        try:
            return await self._client.authorize_redirect(request, redirect_uri)
        except Exception:
            raise OIDCProviderUnavailable from None

    async def authenticate_callback(self, request: Request) -> VerifiedIdentity:
        try:
            token = await self._client.authorize_access_token(request)
        except self._oauth_error_type:
            raise OIDCAuthenticationFailed from None
        except Exception:
            raise OIDCProviderUnavailable from None

        claims = token.get("userinfo") if isinstance(token, Mapping) else None
        if not isinstance(claims, Mapping):
            raise OIDCAuthenticationFailed("The provider returned no verified identity claims.")
        if claims.get("iss") != self._expected_issuer:
            raise OIDCAuthenticationFailed("The provider returned an unexpected issuer claim.")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            raise OIDCAuthenticationFailed("The provider returned no valid subject claim.")
        return VerifiedIdentity(subject=subject)


def create_authlib_oidc_provider(
    *,
    issuer: str,
    client_id: str,
    client_secret: str,
) -> AuthlibOIDCProvider:
    """Construct an Authlib OIDC client from one explicit trusted issuer."""
    try:
        import importlib

        base_client = importlib.import_module("authlib.integrations.base_client")
        starlette_client = importlib.import_module("authlib.integrations.starlette_client")
    except ImportError as exc:
        raise RuntimeError(
            "Install qamesh-cloud[server] to enable the hosted OIDC service."
        ) from exc

    oauth_error_type = base_client.OAuthError
    oauth_type = starlette_client.OAuth
    oauth = oauth_type()
    discovery_url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
    oauth.register(
        name="qamesh",
        client_id=client_id,
        client_secret=client_secret,
        issuer=issuer,
        server_metadata_url=discovery_url,
        client_kwargs={"scope": "openid", "code_challenge_method": "S256"},
    )
    client = oauth.create_client("qamesh")
    if client is None:
        raise RuntimeError("The configured OIDC client could not be created.")
    return AuthlibOIDCProvider(client, oauth_error_type, issuer)
