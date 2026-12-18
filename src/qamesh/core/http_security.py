"""Shared HTTP bind, Bearer auth, and Host/Origin validation helpers."""

from __future__ import annotations

import hmac
import ipaddress
import os
import re
import urllib.parse
from collections.abc import Sequence

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
SERVER_TOKEN_ENV_VAR = "QAMESH_SERVER_TOKEN"
_HOST_CONTROL_RE = re.compile(r"[\s\x00-\x1f\x7f@/\\]")


def _extract_host_and_port(host_header: str) -> tuple[str, int | None] | None:
    trimmed = host_header.strip().lower()
    if not trimmed or _HOST_CONTROL_RE.search(trimmed):
        return None

    if trimmed.startswith("["):
        match = re.fullmatch(r"\[([^\]]+)\](?::([0-9]{1,5}))?", trimmed)
        if not match:
            return None
        raw_ip, raw_port = match.group(1), match.group(2)
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            return None
        hostname = str(ip_obj)
    else:
        if "]" in trimmed or trimmed.count(":") > 1:
            return None
        hostname, sep, raw_port_part = trimmed.partition(":")
        raw_port = raw_port_part if sep else None
        hostname = hostname.rstrip(".")
        if not hostname:
            return None
        if raw_port is not None and not raw_port.isdigit():
            return None

    port: int | None = None
    if raw_port is not None:
        try:
            port = int(raw_port)
        except ValueError:
            return None
        if port < 1 or port > 65535:
            return None

    return hostname, port


def is_wildcard_host(host: str) -> bool:
    """Return True if *host* represents a wildcard remote interface (`0.0.0.0` or `::`)."""
    normalized = host.strip().lower().strip("[]").rstrip(".")
    if normalized in {"0.0.0.0", "::"}:
        return True
    try:
        return bool(ipaddress.ip_address(normalized).is_unspecified)
    except ValueError:
        return False


def is_loopback_host(host: str) -> bool:
    """Return True if *host* refers to a local loopback interface."""
    normalized = host.strip().lower().strip("[]").rstrip(".")
    if normalized in _LOOPBACK_HOSTS:
        return True
    try:
        ip_obj = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    if ip_obj.is_loopback:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped.is_loopback
    return False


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
    allowed_hosts: Sequence[str] = (),
    environment: str = "local",
    service_name: str = "QAMesh HTTP server",
) -> str | None:
    """Fail closed when binding an HTTP server non-locally without auth/Host allowlist."""
    has_explicit_hosts = any(item.strip() for item in allowed_hosts)
    if is_wildcard_host(host) and not has_explicit_hosts:
        raise ValueError(
            f"Refusing to bind {service_name} to wildcard address '{host}' without an explicit "
            "Host allowlist. Pass --allowed-host (or configure mcp.allowed_hosts)."
        )
    resolved_token = resolve_server_auth_token(auth_token)
    if allow_insecure_remote and environment.strip().lower() in {"prod", "production", "staging"}:
        raise ValueError(
            f"Refusing --allow-insecure-remote for {service_name} in environment "
            f"'{environment}'; insecure remote mode is restricted to local/development mode."
        )
    if not is_loopback_host(host) and resolved_token is None and not allow_insecure_remote:
        raise ValueError(
            f"Refusing to bind {service_name} to non-loopback host '{host}' without "
            f"authentication. Pass --auth-token (or set {SERVER_TOKEN_ENV_VAR}), bind to "
            "127.0.0.1/localhost, or explicitly pass --allow-insecure-remote (dev-only)."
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


def is_allowed_host(
    host_header: str | None,
    *,
    bound_host: str,
    extra_allowed_hosts: Sequence[str] = (),
) -> bool:
    """Validate incoming HTTP Host header against bound host, loopback, or allowlist."""
    if not host_header or not host_header.strip():
        return False
    parsed = _extract_host_and_port(host_header)
    if parsed is None:
        return False
    hostname, port = parsed

    allowed_patterns = [item.strip().lower() for item in extra_allowed_hosts if item.strip()]
    for pattern in allowed_patterns:
        if pattern.endswith(":*"):
            base_host = pattern[:-2].strip("[]").rstrip(".")
            if hostname == base_host:
                return True
        else:
            pat_parsed = _extract_host_and_port(pattern)
            if pat_parsed is None:
                continue
            pat_host, pat_port = pat_parsed
            if pat_port is not None:
                if hostname == pat_host and port == pat_port:
                    return True
            elif hostname == pat_host:
                return True

    if is_loopback_host(bound_host):
        return is_loopback_host(hostname)

    if is_wildcard_host(bound_host):
        # Wildcard remote binds MUST fail closed unless Host matches an explicit allowlist.
        return False

    norm_bound = bound_host.strip().lower().strip("[]").rstrip(".")
    return hostname == norm_bound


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
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        return False
    parsed = urllib.parse.urlparse(cleaned)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return False

    orig_host_parsed = _extract_host_and_port(parsed.netloc)
    if orig_host_parsed is None:
        return False
    orig_host, orig_port = orig_host_parsed

    for pattern in extra_allowed_origins:
        norm = pattern.strip().lower().rstrip("/")
        if not norm:
            continue
        if norm.endswith(":*"):
            pat_parsed = urllib.parse.urlparse(norm[:-2])
            pat_host_parsed = (
                _extract_host_and_port(pat_parsed.netloc) if pat_parsed.netloc else None
            )
            if (
                pat_host_parsed is not None
                and parsed.scheme == pat_parsed.scheme
                and orig_host == pat_host_parsed[0]
            ):
                return True
        else:
            pat_parsed = urllib.parse.urlparse(norm)
            pat_host_parsed = (
                _extract_host_and_port(pat_parsed.netloc) if pat_parsed.netloc else None
            )
            if (
                pat_host_parsed is not None
                and parsed.scheme == pat_parsed.scheme
                and orig_host_parsed == pat_host_parsed
            ):
                return True

    # Allow exact same-origin (host + port) match against validated incoming Host header.
    if host_header:
        host_parsed = _extract_host_and_port(host_header)
        if host_parsed is not None:
            host_name, host_port = host_parsed
            if orig_host == host_name and orig_port == host_port:
                return True
            if (
                is_loopback_host(bound_host)
                and is_loopback_host(orig_host)
                and is_loopback_host(host_name)
                and orig_port == host_port
            ):
                return True

    return False
