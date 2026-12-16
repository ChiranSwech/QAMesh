"""Unit tests for QAMesh configuration loading, overrides, and secret redaction."""

from __future__ import annotations

from pathlib import Path

import pytest

from qamesh.core.config import ConfigError, load_config, redact_secrets


def test_load_default_config_when_no_file_exists(tmp_path: Path) -> None:
    cfg = load_config(cwd=tmp_path)
    assert cfg.version == "1"
    assert cfg.project_name == "qamesh-project"
    assert cfg.storage.backend == "sqlite"


def test_load_yaml_and_env_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "qamesh.yaml"
    cfg_file.write_text(
        """
version: "1"
project_name: demo-app
environment: staging
engines:
  dummy:
    enabled: true
    options:
      scenario: pass
      api_token: super-secret-value
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("QAMESH_ENV", "prod-readonly")
    monkeypatch.setenv("QAMESH_PROJECT", "overridden-app")

    cfg = load_config(config_path=cfg_file)
    assert cfg.project_name == "overridden-app"
    assert cfg.environment == "prod-readonly"

    redacted = redact_secrets(cfg.model_dump(mode="json"))
    assert redacted["engines"]["dummy"]["options"]["api_token"] == "***REDACTED***"
    assert redacted["engines"]["dummy"]["options"]["scenario"] == "pass"


def test_invalid_yaml_or_unknown_key_raises_config_error(tmp_path: Path) -> None:
    bad_file = tmp_path / "qamesh.yaml"
    bad_file.write_text("unknown_top_key: 123\n", encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(config_path=bad_file)

    missing = tmp_path / "does_not_exist.yaml"
    with pytest.raises(ConfigError):
        load_config(config_path=missing)
