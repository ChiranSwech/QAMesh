"""Shared HTTP bind, Bearer auth, and Host/Origin validation helpers."""

from __future__ import annotations

import hmac
import os
import urllib.parse
from collections.abc import Sequence

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
SERVER_TOKEN_ENV_VAR = "QAMESH_SERVER_TOKEN"


def is_loopback_host(host: str) -> bool:
    """Return True if *host* refers to a local loopback interface."""
    normalized = host.strip().lower().strip("[]")
    return normalized in _LOOPBACK_HOSTS


def resolve_server_auth_token(explicit_token: str | None = None) -> str | None:
    """Return trimmed non-empty server token from argument or environment variable."""
    raw = explicit_token if explicit_token is not None else os.environ.get(SERVER_TOKEN_ENV_VAR)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def validate_http_bind_security(
    *,
    host: str,
    auth_token: str | None = None,
    allow_insecure_remote: bool = False,
    service_name: str = "QAMesh HTTP server",
) -> str | None:
    """Fail closed when binding an HTTP server non-locally without authentication."""
    resolved_token = resolve_server_auth_token(auth_token)
    if not is_loopback_host(host) and resolved_token is None and not allow_insecure_remote:
        raise ValueError(
            f"Refusing to bind {service_name} to non-loopback host '{host}' without "
            f"authentication. Pass --auth-token (or set {SERVER_TOKEN_ENV_VAR}), bind to "
            "127.0.0.1/localhost, or explicitly pass --allow-insecure-remote."
        )
    return resolved_token


def verify_bearer_authorization(
    authorization_header: str | None,
    expected_token: str,
) -> bool:
    """Verify an HTTP `Authorization: Bearer <token>` header in constant time."""
    if not authorization_header:
        return False
    scheme, sep, token = authorization_header.strip().partition(" ")
    if not sep or scheme.lower() != "bearer":
        return False
    provided = token.strip()
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected_token.encode("utf-8"))


def _strip_host_port(host_header: str) -> str:
    trimmed = host_header.strip().lower()
    if trimmed.startswith("["):
        end_bracket = trimmed.find("]")
        if end_bracket != -1:
            return trimmed[1:end_bracket]
    hostname, _, _port = trimmed.partition(":")
    return hostname


def is_allowed_host(
    host_header: str | None,
    *,
    bound_host: str,
    extra_allowed_hosts: Sequence[str] = (),
) -> bool:
    """Validate incoming HTTP Host header against bound host, loopback, or allowlist."""
    if not host_header or not host_header.strip():
        return False
    raw = host_header.strip().lower()
    hostname = _strip_host_port(raw)

    allowed_lower = {item.strip().lower() for item in extra_allowed_hosts if item.strip()}
    for pattern in allowed_lower:
        if pattern.endswith(":*"):
            base = pattern[:-2].strip("[]")
            if hostname == base or raw.startswith(pattern[:-1]):
                return True
        elif raw == pattern or hostname == pattern.strip("[]"):
            return True

    if is_loopback_host(bound_host):
        return hostname in _LOOPBACK_HOSTS

    # Non-loopback wildcard bind (0.0.0.0 / ::) accepts concrete IP/hostname unless pinned.
    norm_bound = bound_host.strip().lower().strip("[]")
    if norm_bound in {"0.0.0.0", "::"}:
        return bool(hostname)
    return hostname == norm_bound or hostname in _LOOPBACK_HOSTS


def is_allowed_origin(
    origin_header: str | None,
    *,
    host_header: str | None,
    bound_host: str,
    extra_allowed_origins: Sequence[str] = (),
) -> bool:
    """Reject cross-origin browser requests unless explicitly allowlisted or same-origin."""
    if origin_header is None or not origin_header.strip():
        return True

    cleaned = origin_header.strip().lower().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False

    for pattern in extra_allowed_origins:
        norm = pattern.strip().lower().rstrip("/")
        if not norm:
            continue
        if norm.endswith(":*"):
            if cleaned.startswith(norm[:-1]):
                return True
        elif cleaned == norm:
            return True

    # Allow exact same-origin match against incoming Host header.
    if host_header:
        host_netloc = host_header.strip().lower()
        if parsed.netloc == host_netloc:
            return True

    # When bound to loopback, allow loopback browser origins explicitly on local ports.
    if is_loopback_host(bound_host):
        origin_host = (parsed.hostname or "").lower().strip("[]")
        if origin_host in _LOOPBACK_HOSTS:
            return True

    return False
