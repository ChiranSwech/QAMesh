"""Structured logging with automatic secret redaction for QAMesh."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from qamesh.core.config.loader import redact_secrets, redact_text


class SecretRedactionFilter(logging.Filter):
    """Logging filter that redacts sensitive messages and attributes on log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        extra_data = getattr(record, "extra_data", None)
        if isinstance(extra_data, dict):
            record.extra_data = redact_secrets(extra_data)
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        sanitized = redact_text(rendered)
        if sanitized != rendered:
            record.msg = sanitized
            record.args = None
        return True


class RedactingFormatter(logging.Formatter):
    """Plain-text log formatter that also redacts tracebacks and exceptions."""

    def formatException(self, ei: Any) -> str:
        return redact_text(super().formatException(ei))


class JsonLogFormatter(logging.Formatter):
    """Single-line JSON formatter writing redacted logs to stderr."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        extra_data = getattr(record, "extra_data", None)
        if isinstance(extra_data, dict):
            payload["data"] = redact_secrets(extra_data)
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", json_format: bool = False) -> logging.Logger:
    """Configure the root `qamesh` logger to emit clean output on stderr."""
    logger = logging.getLogger("qamesh")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    for existing in list(logger.handlers):
        logger.removeHandler(existing)

    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(SecretRedactionFilter())
    if json_format:
        handler.setFormatter(JsonLogFormatter())
    else:
        handler.setFormatter(
            RedactingFormatter(fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
    logger.addHandler(handler)
    return logger
