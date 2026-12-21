"""Unit tests for local zero-network test-management mapping diagnostics."""

from __future__ import annotations

from qamesh.core.events import EventSchemaV1, EventStatus, LayerType, new_trace_id
from qamesh.notifiers.test_management import check_mappings


def test_check_mappings_reports_unmapped_collisions_and_invalid_ints() -> None:
    tid = new_trace_id()
    events = [
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="selenium",
            layer=LayerType.WEB,
            suite_name="auth",
            test_case="login_ok",
            status=EventStatus.PASSED,
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="selenium",
            layer=LayerType.WEB,
            suite_name="auth",
            test_case="login_bad",
            status=EventStatus.FAILED,
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="selenium",
            layer=LayerType.WEB,
            suite_name="cart",
            test_case="add_item",
            status=EventStatus.PASSED,
        ),
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="selenium",
            layer=LayerType.WEB,
            suite_name="cart",
            test_case="remove_item",
            status=EventStatus.PASSED,
            metadata={"testrail_case_id": "not-an-int"},
        ),
    ]

    result = check_mappings(
        events,
        direct_metadata_key="testrail_case_id",
        id_map={"login_ok": 101, "login_bad": 101},
        require_integer_ids=True,
    )
    assert result["ready"] is False
    assert result["total_events"] == 4
    assert result["mapped_events"] == 3
    assert result["unmapped_tests"] == ["add_item"]
    assert result["duplicate_external_ids"] == {"101": ["auth::login_bad", "auth::login_ok"]}
    assert result["invalid_integer_ids"] == {"remove_item": "not-an-int"}


def test_check_mappings_ready_when_clean() -> None:
    tid = new_trace_id()
    events = [
        EventSchemaV1(
            run_id="r1",
            trace_id=tid,
            engine_name="selenium",
            layer=LayerType.WEB,
            suite_name="auth",
            test_case="login_ok",
            status=EventStatus.PASSED,
            metadata={"xray_test_key": "QA-101"},
        ),
    ]
    result = check_mappings(
        events,
        direct_metadata_key="xray_test_key",
        id_map={},
        require_integer_ids=False,
    )
    assert result["ready"] is True
    assert result["unmapped_tests"] == []
    assert result["duplicate_external_ids"] == {}
    assert result["invalid_integer_ids"] == {}
