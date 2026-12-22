"""YAML configuration loader, environment overrides, and secret redaction."""

from __future__ import annotations

import base64
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import ValidationError

from qamesh.core.config.models import QAMeshConfig

DEFAULT_CONFIG_FILENAMES: tuple[str, ...] = ("qamesh.yaml", "qamesh.yml")
REDACTED_VALUE = "***REDACTED***"
SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "auth_header",
    "credential",
    "private_key",
    "webhook",
    "cookie",
    "set_cookie",
    "session_id",
    "session_token",
    "jwt",
    "bearer",
    "passphrase",
    "dsn",
    "connection_string",
)
_INLINE_BEARER_RE = re.compile(
    r"(\bBearer\s+)(?!\*{3}REDACTED\*{3})[A-Za-z0-9._~+/=-]{4,}",
    re.IGNORECASE,
)
_INLINE_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
)


def _redact_basic_match(match: re.Match[str]) -> str:
    prefix, token = match.group(1), match.group(2)
    if len(token) >= 8:
        return f"{prefix}{REDACTED_VALUE}"
    if len(token) % 4 == 0:
        try:
            decoded = base64.b64decode(token, validate=True)
            if b":" in decoded:
                return f"{prefix}{REDACTED_VALUE}"
        except Exception:
            pass
    return match.group(0)


_INLINE_BASIC_RE = re.compile(
    r"(\bBasic\s+)(?!\*{3}REDACTED\*{3})([A-Za-z0-9+/]{4,}={0,2})",
    re.IGNORECASE,
)
_INLINE_HEADER_SECRET_RE = re.compile(
    r"(?i)(\b(?:authorization|proxy-authorization|x-api-key|x-api-token|x-auth-token|"
    r"x-csrf-token|x-amz-security-token|x-session-token|private-token)"
    r"\s*[:=]\s*)(?!Bearer\b|Basic\b|\*{3}REDACTED\*{3})[^\s\r\n\"'`,;}{]{4,}"
)
_INLINE_COOKIE_HEADER_RE = re.compile(
    r"(?i)(\b(?:set-)?cookie\s*[:=]\s*)(?!\*{3}REDACTED\*{3})"
    r"(?:[\"'][^\"'\r\n]{4,}[\"']"
    r"|[^\s;=\"'\r\n]+=[^\s;\"'\r\n]+(?:\s*;\s*[^\s;=\"'\r\n]+(?:=[^\s;\"'\r\n]+)?)*"
    r"|[^\s;\"'\r\n]{4,})"
)
_INLINE_URL_CREDENTIALS_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@?#]+:)(?!\*{3}REDACTED\*{3})([^/\s@?#]+)(@)"
    r"|([a-zA-Z][a-zA-Z0-9+.-]*://)(?!\*{3}REDACTED\*{3})([^/\s:@?#]+)(@)"
)


def _redact_url_credentials_match(match: re.Match[str]) -> str:
    prefix = match.group(1) or match.group(4) or ""
    suffix = match.group(3) or match.group(6) or ""
    return f"{prefix}{REDACTED_VALUE}{suffix}"


_INLINE_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:token|access_token|id_token|refresh_token|auth|api_key|apikey|key|"
    r"secret|client_secret|password|passwd|private_key|signature|sig|jwt|session|session_id|"
    r"code|pat|aws_secret_access_key|x-amz-signature|x-amz-credential|"
    r"x-amz-security-token)=)(?!\*{3}REDACTED\*{3})([^&\s\"'<>]+)"
)
_INLINE_ASSIGNMENT_SECRET_RE = re.compile(
    r"(?i)((?<![A-Za-z0-9])(?:password|passwd|api_key|apikey|api_token|secret|client_secret|"
    r"auth_token|access_token|refresh_token|bearer_token|session_id|session_token|token|"
    r"private_key)\s*[:=]\s*[\"']?)(?!\*{3}REDACTED\*{3})([^\"',\s\}\]\r\n]{4,})([\"']?)"
)
_INLINE_PROVIDER_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"gh[pousr]_[A-Za-z0-9]{16,}|"
    r"sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AIza[0-9A-Za-z_-]{20,}|"
    r"AKIA[0-9A-Z]{16}"
    r")"
)
_INLINE_WEBHOOK_URL_RE = re.compile(
    r"(https?://hooks\.slack\.com/services/)(?!\*{3}REDACTED\*{3})[^\s\"'<>]+|"
    r"(https?://[^/\s]*webhook\.office\.com/webhookb2/)(?!\*{3}REDACTED\*{3})[^\s\"'<>]+",
    re.IGNORECASE,
)


class ConfigError(Exception):
    """Raised when configuration cannot be parsed or fails schema validation."""


def is_sensitive_key(key: str) -> bool:
    """Return True if a configuration key likely contains a secret value."""
    normalized = key.lower().replace("-", "_")
    return normalized == "auth" or any(marker in normalized for marker in SENSITIVE_KEY_MARKERS)


def redact_text(text: str) -> str:
    """Mask inline tokens, credentials, URL secrets, and cookie values in freeform text."""
    sanitized = _INLINE_BEARER_RE.sub(rf"\1{REDACTED_VALUE}", text)
    sanitized = _INLINE_JWT_RE.sub(REDACTED_VALUE, sanitized)
    sanitized = _INLINE_PROVIDER_TOKEN_RE.sub(REDACTED_VALUE, sanitized)
    sanitized = _INLINE_BASIC_RE.sub(_redact_basic_match, sanitized)
    sanitized = _INLINE_HEADER_SECRET_RE.sub(rf"\1{REDACTED_VALUE}", sanitized)
    sanitized = _INLINE_COOKIE_HEADER_RE.sub(rf"\1{REDACTED_VALUE}", sanitized)
    sanitized = _INLINE_URL_CREDENTIALS_RE.sub(_redact_url_credentials_match, sanitized)
    sanitized = _INLINE_URL_QUERY_SECRET_RE.sub(rf"\1{REDACTED_VALUE}", sanitized)
    sanitized = _INLINE_ASSIGNMENT_SECRET_RE.sub(rf"\1{REDACTED_VALUE}\3", sanitized)
    sanitized = _INLINE_WEBHOOK_URL_RE.sub(
        lambda m: (m.group(1) or m.group(2) or "") + REDACTED_VALUE,
        sanitized,
    )
    return sanitized


def redact_secrets(value: Any) -> Any:
    """Recursively mask sensitive fields and inline secrets in structures and text."""
    if isinstance(value, Mapping):
        mapping = cast(Mapping[object, object], value)
        redacted: dict[str, Any] = {}
        for k, v in mapping.items():
            key_str = str(k)
            if is_sensitive_key(key_str) and v not in (None, "", []):
                redacted[key_str] = REDACTED_VALUE
            else:
                redacted[key_str] = redact_secrets(v)
        return redacted
    if isinstance(value, list):
        items = cast(list[object], value)
        return [redact_secrets(item) for item in items]
    if isinstance(value, tuple):
        items_tuple = cast(tuple[object, ...], value)
        return tuple(redact_secrets(item) for item in items_tuple)
    if isinstance(value, str):
        return redact_text(value)
    return value


def find_config_file(cwd: Path | None = None) -> Path | None:
    """Find the first default QAMesh configuration file in the working directory."""
    root = cwd or Path.cwd()
    for name in DEFAULT_CONFIG_FILENAMES:
        candidate = root / name
        if candidate.is_file():
            return candidate
    return None


def _apply_env_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    merged = dict(raw)
    if project := os.environ.get("QAMESH_PROJECT"):
        merged["project_name"] = project
    if env := os.environ.get("QAMESH_ENV"):
        merged["environment"] = env

    if db_path := os.environ.get("QAMESH_DB_PATH"):
        storage = dict(merged.get("storage") or {})
        storage["sqlite_path"] = db_path
        merged["storage"] = storage

    if artifacts_dir := os.environ.get("QAMESH_ARTIFACTS_DIR"):
        execution = dict(merged.get("execution") or {})
        execution["artifacts_dir"] = artifacts_dir
        merged["execution"] = execution

    if log_level := os.environ.get("QAMESH_LOG_LEVEL"):
        logging_cfg = dict(merged.get("logging") or {})
        logging_cfg["level"] = log_level.upper()
        merged["logging"] = logging_cfg

    return merged


def load_config(config_path: Path | None = None, cwd: Path | None = None) -> QAMeshConfig:
    """Load, override from environment variables, and validate QAMesh configuration."""
    resolved_path = config_path if config_path is not None else find_config_file(cwd=cwd)
    raw_data: dict[str, Any] = {}

    if resolved_path is not None:
        if not resolved_path.is_file():
            raise ConfigError(f"Configuration file not found: {resolved_path}")
        try:
            loaded = yaml.safe_load(resolved_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ConfigError(f"Invalid YAML in {resolved_path}: {exc}") from exc

        if loaded is None:
            raw_data = {}
        elif isinstance(loaded, dict):
            loaded_dict = cast(dict[object, object], loaded)
            raw_data = {str(k): v for k, v in loaded_dict.items()}
        else:
            raise ConfigError(f"Top-level YAML in {resolved_path} must be a mapping")

    overridden = _apply_env_overrides(raw_data)
    try:
        config = QAMeshConfig.model_validate(overridden)
        from qamesh.core.reporting.decision_support import ReleaseGatePolicy

        ReleaseGatePolicy.model_validate(config.release_policy)
        return config
    except ValidationError as exc:
        raise ConfigError(f"Configuration validation failed:\n{exc}") from exc
