"""Canonical event and run secret-redaction helpers preserving fingerprints."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from qamesh.core.config.loader import REDACTED_VALUE, redact_secrets, redact_text
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EvidenceRef,
    ExecutionError,
    RunRecord,
)

_PATH_SEG_SPLIT_RE = re.compile(r"([\\/]+)")
_KNOWN_ARTIFACT_SUFFIXES: frozenset[str] = frozenset(
    {
        ".json",
        ".log",
        ".txt",
        ".md",
        ".html",
        ".png",
        ".jpg",
        ".jpeg",
        ".zip",
        ".yaml",
        ".yml",
        ".ndjson",
        ".py",
        ".ts",
        ".js",
        ".orig",
    }
)


def redact_path(raw_path: str) -> str:
    """Sanitize secrets embedded in displayed evidence paths or artifact filenames."""
    if not raw_path:
        return raw_path
    redacted_whole = redact_text(raw_path)
    parts = _PATH_SEG_SPLIT_RE.split(redacted_whole)
    cleaned: list[str] = []
    for idx, seg in enumerate(parts):
        if not seg or _PATH_SEG_SPLIT_RE.fullmatch(seg):
            cleaned.append(seg)
            continue
        is_last = idx == len(parts) - 1
        suffix = Path(seg).suffix.lower() if is_last else ""
        if suffix in _KNOWN_ARTIFACT_SUFFIXES and len(seg) > len(suffix):
            stem = seg[: -len(suffix)]
            sanitized_stem = redact_text(stem)
            # Also catch separator-delimited key=secret inside filenames after stripping suffix
            if redacted_stem := _redact_filename_kv(sanitized_stem):
                cleaned.append(redacted_stem + suffix)
            else:
                cleaned.append(sanitized_stem + suffix)
        else:
            cleaned.append(_redact_filename_kv(redact_text(seg)))
    return "".join(cleaned)


_FILENAME_SECRET_SEGMENT_RE = re.compile(
    r"(?i)((?:^|[^A-Za-z0-9])(?:api[_-]?key|api[_-]?token|access[_-]?token|"
    r"auth[_-]?token|refresh[_-]?token|session[_-]?token|session[_-]?id|"
    r"client[_-]?secret|private[_-]?key|secret|password|passwd|token|bearer)"
    r"[=:])(?!\*{3}REDACTED\*{3})([^\\/]+)"
)


def _redact_filename_kv(segment: str) -> str:
    return _FILENAME_SECRET_SEGMENT_RE.sub(rf"\1{REDACTED_VALUE}", segment)


def _as_str_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return {str(k): v for k, v in cast(dict[object, Any], raw).items()}
    return {}


def redact_execution_error(error: ExecutionError) -> ExecutionError:
    """Return a copy of *error* with secrets masked in message, stack trace, and details."""
    sanitized_msg = redact_text(error.message)
    sanitized_trace = redact_text(error.stack_trace) if error.stack_trace is not None else None
    sanitized_details = redact_secrets(error.details)
    return ExecutionError(
        error_type=error.error_type,
        message=sanitized_msg,
        stack_trace=sanitized_trace,
        details=_as_str_dict(sanitized_details),
    )


def redact_evidence_ref(ref: EvidenceRef, *, sanitize_path: bool = False) -> EvidenceRef:
    """Return a copy of *ref* with secrets masked in metadata and optional display path."""
    sanitized_desc = redact_text(ref.description) if ref.description is not None else None
    sanitized_meta = redact_secrets(ref.metadata)
    return EvidenceRef(
        evidence_id=ref.evidence_id,
        kind=ref.kind,
        path=redact_path(ref.path) if sanitize_path else ref.path,
        media_type=ref.media_type,
        sha256=ref.sha256,
        description=sanitized_desc,
        metadata=_as_str_dict(sanitized_meta),
    )


def redact_event(event: EventSchemaV1, *, sanitize_paths: bool = False) -> EventSchemaV1:
    """Return an immutable copy of *event* with secrets masked and fingerprint preserved."""
    sanitized_device = redact_secrets(event.device_info)
    sanitized_meta = redact_secrets(event.metadata)
    return event.model_copy(
        update={
            "device_info": _as_str_dict(sanitized_device),
            "evidence": [
                redact_evidence_ref(ref, sanitize_path=sanitize_paths) for ref in event.evidence
            ],
            "error": redact_execution_error(event.error) if event.error is not None else None,
            "metadata": _as_str_dict(sanitized_meta),
        }
    )


def redact_run(run: RunRecord) -> RunRecord:
    """Return an immutable copy of *run* with secrets masked in metadata."""
    sanitized_meta = redact_secrets(run.metadata)
    return run.model_copy(
        update={
            "metadata": _as_str_dict(sanitized_meta),
        }
    )
