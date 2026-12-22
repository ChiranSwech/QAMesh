"""Canonical event and run secret-redaction helpers preserving fingerprints."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, cast

from qamesh.core.config.loader import REDACTED_VALUE, redact_secrets, redact_text
from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EvidenceRef,
    ExecutionError,
    RunProvenance,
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
        ".webp",
        ".svg",
        ".mp4",
        ".webm",
        ".zip",
        ".yaml",
        ".yml",
        ".ndjson",
        ".har",
        ".xml",
        ".csv",
        ".py",
        ".ts",
        ".js",
        ".orig",
    }
)
_FILENAME_SECRET_SEGMENT_RE = re.compile(
    r"(?i)((?:^|[^A-Za-z0-9])(?:api[_-]?key|api[_-]?token|access[_-]?token|"
    r"auth[_-]?token|refresh[_-]?token|session[_-]?token|session[_-]?id|"
    r"client[_-]?secret|private[_-]?key|secret|password|passwd|token|bearer)"
    r"[=:])(?!\*{3}REDACTED\*{3})([^\\/]+)"
)
_BEARER_PATH_SEGMENT_RE = re.compile(
    r"(?i)((?:^|[^A-Za-z0-9])bearer(?:\s+|%20|[_=:-]))"
    r"(?!\*{3}REDACTED\*{3})([A-Za-z0-9._~+/=-]{4,})"
)


def _redact_filename_kv(segment: str) -> str:
    masked = _FILENAME_SECRET_SEGMENT_RE.sub(rf"\1{REDACTED_VALUE}", segment)
    return _BEARER_PATH_SEGMENT_RE.sub(rf"\1{REDACTED_VALUE}", masked)


def _redact_path_segment(segment: str, *, is_last: bool) -> str:
    suffix = Path(segment).suffix.lower() if is_last else ""
    if suffix in _KNOWN_ARTIFACT_SUFFIXES and len(segment) > len(suffix):
        stem = segment[: -len(suffix)]
        return _redact_filename_kv(redact_text(stem)) + suffix
    return _redact_filename_kv(redact_text(segment))


def redact_path(raw_path: str) -> str:
    """Sanitize secrets embedded in displayed evidence paths or artifact filenames."""
    if not raw_path:
        return raw_path
    source = redact_text(raw_path) if "://" in raw_path else raw_path
    parts = _PATH_SEG_SPLIT_RE.split(source)
    cleaned: list[str] = []
    for idx, seg in enumerate(parts):
        if not seg or _PATH_SEG_SPLIT_RE.fullmatch(seg):
            cleaned.append(seg)
            continue
        is_last = idx == len(parts) - 1
        cleaned.append(_redact_path_segment(seg, is_last=is_last))
    return "".join(cleaned)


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
    sanitized_dimensions = {
        field_name: (redact_text(value) if isinstance(value, str) else value)
        for field_name in ("owner", "priority", "module", "feature", "test_id")
        if (value := getattr(event, field_name)) is not None
    }
    return event.model_copy(
        update={
            "device_info": _as_str_dict(sanitized_device),
            "evidence": [
                redact_evidence_ref(ref, sanitize_path=sanitize_paths) for ref in event.evidence
            ],
            "error": redact_execution_error(event.error) if event.error is not None else None,
            "metadata": _as_str_dict(sanitized_meta),
            **sanitized_dimensions,
        }
    )


def _safe_sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _is_confined_path(
    candidate: Path,
    allowed_dirs: tuple[Path, ...] | None,
) -> bool:
    if allowed_dirs is None:
        return True
    if not allowed_dirs:
        return False
    try:
        resolved = candidate.resolve()
        resolved_bases = tuple(base.resolve() for base in allowed_dirs)
    except OSError:
        return False
    return any(resolved == base or base in resolved.parents for base in resolved_bases)


def _segment_matches_redacted(entry_name: str, pattern_segment: str) -> bool:
    if REDACTED_VALUE not in pattern_segment:
        return entry_name == pattern_segment
    pieces = pattern_segment.split(REDACTED_VALUE)
    regex = "^" + ".*".join(re.escape(piece) for piece in pieces) + "$"
    return re.fullmatch(regex, entry_name, flags=re.DOTALL) is not None


def _walk_redacted_segments(
    current_dir: Path,
    tail_parts: tuple[str, ...],
    *,
    allowed_dirs: tuple[Path, ...] | None,
    resolved_allowed: tuple[Path, ...] | None,
    out: list[Path],
    budget: list[int],
) -> None:
    if not tail_parts or budget[0] <= 0 or len(out) >= 32:
        return
    head, rest = tail_parts[0], tail_parts[1:]
    try:
        entries = list(os.scandir(current_dir))
    except OSError:
        return

    for entry in sorted(entries, key=lambda item: item.name):
        budget[0] -= 1
        if budget[0] < 0 or len(out) >= 32:
            return
        if entry.is_symlink():
            continue
        if not _segment_matches_redacted(entry.name, head):
            continue
        candidate = Path(entry.path)
        if not rest:
            if entry.is_file(follow_symlinks=False) and _is_confined_path(candidate, allowed_dirs):
                out.append(candidate.resolve())
            continue
        if not entry.is_dir(follow_symlinks=False):
            continue
        if resolved_allowed is not None:
            try:
                res_cand = candidate.resolve()
            except OSError:
                continue
            can_reach_allowed = any(
                res_cand == base or base in res_cand.parents or res_cand in base.parents
                for base in resolved_allowed
            )
            if not can_reach_allowed:
                continue
        _walk_redacted_segments(
            candidate,
            rest,
            allowed_dirs=allowed_dirs,
            resolved_allowed=resolved_allowed,
            out=out,
            budget=budget,
        )


def resolve_evidence_file(
    ref_or_path: EvidenceRef | str | Path,
    *,
    root_dir: Path | None = None,
    allowed_dirs: tuple[Path, ...] | None = None,
    expected_sha256: str | None = None,
) -> Path | None:
    """Resolve an EvidenceRef on disk inside *allowed_dirs*, supporting redacted display paths."""
    if isinstance(ref_or_path, EvidenceRef):
        raw_str = ref_or_path.path
        sha = expected_sha256 if expected_sha256 is not None else ref_or_path.sha256
    else:
        raw_str = str(ref_or_path)
        sha = expected_sha256

    if not raw_str:
        return None
    raw_path = Path(raw_str)
    base_path = (
        (root_dir / raw_path) if (root_dir is not None and not raw_path.is_absolute()) else raw_path
    )

    try:
        is_direct_file = base_path.is_file()
    except OSError:
        is_direct_file = False

    if is_direct_file:
        try:
            resolved_direct = base_path.resolve()
        except OSError:
            return None
        return resolved_direct if _is_confined_path(resolved_direct, allowed_dirs) else None

    if REDACTED_VALUE not in raw_str:
        return None

    parts = base_path.parts
    first_red_idx = next((idx for idx, part in enumerate(parts) if REDACTED_VALUE in part), -1)
    if first_red_idx < 0:
        return None

    if first_red_idx == 0:
        anchor = (root_dir or Path.cwd()).resolve()
    else:
        anchor = Path(*parts[:first_red_idx])
    try:
        resolved_anchor = anchor.resolve()
    except OSError:
        return None
    if not resolved_anchor.is_dir():
        return None

    resolved_allowed: tuple[Path, ...] | None = None
    if allowed_dirs is not None:
        if not allowed_dirs:
            return None
        try:
            resolved_allowed = tuple(base.resolve() for base in allowed_dirs)
        except OSError:
            return None
        anchor_reachable = any(
            resolved_anchor == base
            or base in resolved_anchor.parents
            or resolved_anchor in base.parents
            for base in resolved_allowed
        )
        if not anchor_reachable:
            return None
    elif len(resolved_anchor.parts) < 2 and root_dir is None:
        return None

    bounded_allowed = allowed_dirs if allowed_dirs is not None else (resolved_anchor,)
    bounded_resolved = resolved_allowed if resolved_allowed is not None else (resolved_anchor,)
    matches: list[Path] = []
    _walk_redacted_segments(
        resolved_anchor,
        tuple(parts[first_red_idx:]),
        allowed_dirs=bounded_allowed,
        resolved_allowed=bounded_resolved,
        out=matches,
        budget=[2000],
    )
    if not matches:
        return None
    if sha is not None:
        sha_matches = [cand for cand in matches if _safe_sha256(cand) == sha]
        if sha_matches:
            return sha_matches[0]
        if len(matches) == 1:
            return matches[0]
        return None
    if len(matches) == 1:
        return matches[0]
    return None


def redact_run(run: RunRecord) -> RunRecord:
    """Return an immutable copy of *run* with secrets masked in metadata."""
    sanitized_meta = redact_secrets(run.metadata)
    sanitized_provenance = run.provenance
    if sanitized_provenance is not None:
        sanitized_provenance = RunProvenance.model_validate(
            redact_secrets(sanitized_provenance.model_dump(mode="json"))
        )
    return run.model_copy(
        update={
            "metadata": _as_str_dict(sanitized_meta),
            "provenance": sanitized_provenance,
        }
    )
