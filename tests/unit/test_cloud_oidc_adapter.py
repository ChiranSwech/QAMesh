"""Authlib adapter error mapping and verified-subject extraction contracts."""

from __future__ import annotations

import sys
from types import ModuleType

import anyio
import pytest

pytest.importorskip("starlette", reason="install qamesh-cloud[server] for OIDC adapter tests")

from qamesh_cloud.identity import (
    AuthlibOIDCProvider,
    OIDCAuthenticationFailed,
    OIDCProviderUnavailable,
    VerifiedIdentity,
    create_authlib_oidc_provider,
)
from starlette.requests import Request
from starlette.responses import RedirectResponse


class FakeOAuthError(Exception):
    pass


class FakeOAuthClient:
    def __init__(self, result: object = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.redirect_uri: str | None = None

    async def authorize_redirect(self, request: Request, redirect_uri: str) -> RedirectResponse:
        self.redirect_uri = redirect_uri
        return RedirectResponse("https://identity.example/authorize")

    async def authorize_access_token(self, request: Request) -> object:
        if self.error is not None:
            raise self.error
        return self.result


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "GET",
            "scheme": "https",
            "path": "/auth/callback",
            "raw_path": b"/auth/callback",
            "query_string": b"code=opaque",
            "headers": [],
            "server": ("qamesh.example", 443),
            "client": ("127.0.0.1", 10000),
            "root_path": "",
        }
    )


def test_authlib_adapter_returns_only_the_verified_subject() -> None:
    async def exercise() -> None:
        client = FakeOAuthClient(
            {"userinfo": {"iss": "https://identity.example", "sub": "issuer|subject"}}
        )
        provider = AuthlibOIDCProvider(client, FakeOAuthError, "https://identity.example")

        identity = await provider.authenticate_callback(_request())

        assert identity == VerifiedIdentity("issuer|subject")

    anyio.run(exercise)


@pytest.mark.parametrize(
    "claims",
    [
        None,
        {},
        {"iss": "https://identity.example", "sub": " "},
        {"iss": "https://evil.example", "sub": "subject"},
    ],
)
def test_authlib_adapter_rejects_missing_or_invalid_verified_subject(claims: object) -> None:
    async def exercise() -> None:
        provider = AuthlibOIDCProvider(
            FakeOAuthClient({"userinfo": claims}),
            FakeOAuthError,
            "https://identity.example",
        )
        with pytest.raises(OIDCAuthenticationFailed):
            await provider.authenticate_callback(_request())

    anyio.run(exercise)


def test_authlib_adapter_maps_oauth_errors_without_exposing_provider_details() -> None:
    async def exercise() -> None:
        provider = AuthlibOIDCProvider(
            FakeOAuthClient(error=FakeOAuthError("private provider detail")),
            FakeOAuthError,
            "https://identity.example",
        )

        with pytest.raises(OIDCAuthenticationFailed) as exc_info:
            await provider.authenticate_callback(_request())

        assert "private provider detail" not in str(exc_info.value)

    anyio.run(exercise)


def test_authlib_adapter_classifies_non_oauth_failures_as_provider_unavailable() -> None:
    async def exercise() -> None:
        provider = AuthlibOIDCProvider(
            FakeOAuthClient(error=ConnectionError("private network detail")),
            FakeOAuthError,
            "https://identity.example",
        )

        with pytest.raises(OIDCProviderUnavailable) as exc_info:
            await provider.authenticate_callback(_request())

        assert "private network detail" not in str(exc_info.value)

    anyio.run(exercise)


def test_authlib_factory_uses_the_configured_issuer_and_minimal_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_client = ModuleType("authlib.integrations.base_client")
    vars(base_client)["OAuthError"] = FakeOAuthError
    starlette_client = ModuleType("authlib.integrations.starlette_client")
    registrations: list[dict[str, object]] = []

    class FakeOAuth:
        def register(self, **kwargs: object) -> None:
            registrations.append(kwargs)

        def create_client(self, name: str) -> FakeOAuthClient:
            return FakeOAuthClient()

    vars(starlette_client)["OAuth"] = FakeOAuth
    monkeypatch.setitem(sys.modules, "authlib", ModuleType("authlib"))
    monkeypatch.setitem(sys.modules, "authlib.integrations", ModuleType("authlib.integrations"))
    monkeypatch.setitem(sys.modules, "authlib.integrations.base_client", base_client)
    monkeypatch.setitem(sys.modules, "authlib.integrations.starlette_client", starlette_client)

    provider = create_authlib_oidc_provider(
        issuer="https://identity.example/tenant",
        client_id="client-id",
        client_secret="client-secret",
    )

    assert isinstance(provider, AuthlibOIDCProvider)
    assert registrations == [
        {
            "name": "qamesh",
            "client_id": "client-id",
            "client_secret": "client-secret",
            "issuer": "https://identity.example/tenant",
            "server_metadata_url": (
                "https://identity.example/tenant/.well-known/openid-configuration"
            ),
            "client_kwargs": {"scope": "openid", "code_challenge_method": "S256"},
        }
    ]


def test_real_authlib_client_can_be_constructed_without_discovery_network_access() -> None:
    pytest.importorskip("authlib", reason="install qamesh-cloud[server] for Authlib integration")

    provider = create_authlib_oidc_provider(
        issuer="https://identity.example",
        client_id="client-id",
        client_secret="client-secret",
    )

    assert isinstance(provider, AuthlibOIDCProvider)
