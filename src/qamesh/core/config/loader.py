"""YAML configuration loader, environment overrides, and secret redaction."""

from __future__ import annotations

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
)
_INLINE_BEARER_RE = re.compile(r"(\bBearer\s+)[A-Za-z0-9._~+/=-]{4,}", re.IGNORECASE)


class ConfigError(Exception):
    """Raised when configuration cannot be parsed or fails schema validation."""


def is_sensitive_key(key: str) -> bool:
    """Return True if a configuration key likely contains a secret value."""
    normalized = key.lower().replace("-", "_")
    return any(marker in normalized for marker in SENSITIVE_KEY_MARKERS)


def redact_secrets(value: Any) -> Any:
    """Recursively mask sensitive fields in dictionaries and lists."""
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
        return _INLINE_BEARER_RE.sub(rf"\1{REDACTED_VALUE}", value)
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
        return QAMeshConfig.model_validate(overridden)
    except ValidationError as exc:
        raise ConfigError(f"Configuration validation failed:\n{exc}") from exc
