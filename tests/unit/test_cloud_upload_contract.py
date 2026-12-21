"""Hosted run-upload payload validation and privacy contracts."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from qamesh_cloud.contracts import RunUploadRequest, opaque_evidence_path, prepare_run_upload

from qamesh.core.events.schema_v1 import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    LayerType,
    RunRecord,
    RunStatus,
)

TRACE_ID = "0123456789abcdef0123456789abcdef"


def _run(*, run_id: str = "run-1", status: RunStatus = RunStatus.PASSED) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        project_name="contract-project",
        trace_id=TRACE_ID,
        status=status,
        started_at=datetime(2026, 12, 20, tzinfo=UTC),
        ended_at=datetime(2026, 12, 20, 0, 0, 1, tzinfo=UTC),
        total_events=1,
    )


def _event(
    *,
    event_id: str = "event-1",
    run_id: str = "run-1",
    trace_id: str = TRACE_ID,
    evidence: list[EvidenceRef] | None = None,
) -> EventSchemaV1:
    return EventSchemaV1(
        event_id=event_id,
        run_id=run_id,
        trace_id=trace_id,
        engine_name="dummy",
        layer=LayerType.CORE,
        suite_name="contract-suite",
        test_case="contract-case",
        status=EventStatus.PASSED,
        evidence=evidence or [],
    )


def test_prepare_run_upload_redacts_metadata_and_removes_local_evidence_paths() -> None:
    run = _run().model_copy(update={"metadata": {"api_token": "run-secret-token"}})
    event = _event(
        evidence=[
            EvidenceRef(
                evidence_id="evidence-1",
                kind=EvidenceKind.SCREENSHOT,
                path=r"C:\Users\alice\Desktop\auth_token=local-secret.png",
                metadata={"password": "evidence-secret"},
            )
        ]
    )

    request = prepare_run_upload(run, [event])
    payload = request.model_dump_json()

    assert request.evidence_mode == "metadata_only"
    assert request.events[0].evidence[0].path == opaque_evidence_path("evidence-1")
    assert "C:\\Users" not in payload
    assert "alice" not in payload
    assert "local-secret" not in payload
    assert "run-secret-token" not in payload
    assert "evidence-secret" not in payload
    assert "REDACTED" in payload


@pytest.mark.parametrize(
    ("run", "events", "error"),
    [
        (_run(status=RunStatus.RUNNING), [_event()], "Only completed runs"),
        (_run(), [_event(run_id="another-run")], "must belong to the uploaded run"),
        (_run(), [_event(trace_id="f" * 32)], "must use the uploaded run trace ID"),
        (_run(), [_event(), _event(event_id="event-1")], "event IDs must be unique"),
        (
            _run(),
            [
                _event(
                    evidence=[
                        EvidenceRef(
                            evidence_id="same-evidence",
                            kind=EvidenceKind.LOG,
                            path=opaque_evidence_path("same-evidence"),
                        )
                    ]
                ),
                _event(
                    event_id="event-2",
                    evidence=[
                        EvidenceRef(
                            evidence_id="same-evidence",
                            kind=EvidenceKind.LOG,
                            path=opaque_evidence_path("same-evidence"),
                        )
                    ],
                ),
            ],
            "evidence IDs must be unique",
        ),
        (
            _run(),
            [
                _event(
                    evidence=[
                        EvidenceRef(
                            evidence_id="evidence-1",
                            kind=EvidenceKind.SCREENSHOT,
                            path=r"C:\Users\alice\screenshot.png",
                        )
                    ]
                )
            ],
            "opaque hosted references",
        ),
    ],
)
def test_upload_request_rejects_invalid_relationships_or_local_paths(
    run: RunRecord,
    events: list[EventSchemaV1],
    error: str,
) -> None:
    with pytest.raises(ValidationError, match=error):
        RunUploadRequest(run=run, events=tuple(events))


def test_upload_contract_rejects_client_supplied_tenant_scope() -> None:
    request = prepare_run_upload(_run(), [_event()])
    payload = request.model_dump(mode="json")
    payload["organization_id"] = "untrusted-organization"

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        RunUploadRequest.model_validate(payload)
