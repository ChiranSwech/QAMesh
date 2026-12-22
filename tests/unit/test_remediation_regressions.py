"""Unit regression tests covering Sprint 5 security, reliability, and intelligence fixes."""

from __future__ import annotations

import ast
import json
import os
import struct
import sys
import time
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from qamesh.core.config import (
    ExecutionConfig,
    QAMeshConfig,
    StorageConfig,
    redact_secrets,
    redact_text,
)
from qamesh.core.contracts import (
    EngineContext,
    EngineMetadata,
    EngineResult,
    ExecutionRequest,
    LLMCompletionResponse,
    ProviderMetadata,
)
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    LayerType,
    RunRecord,
    RunStatus,
    extract_traceparent,
    inject_traceparent_headers,
    merge_tracestate,
    redact_event,
    redact_path,
)
from qamesh.core.execution import (
    ExecutionPolicy,
    ExecutionPolicyError,
    ExecutionRunner,
    PermissionDeniedError,
    SessionLockError,
    SessionLockManager,
    validate_generated_test_destination,
)
from qamesh.core.execution.subprocess_utils import run_managed_subprocess
from qamesh.core.http_security import (
    is_allowed_host,
    is_allowed_origin,
    is_loopback_host,
    validate_http_bind_security,
)
from qamesh.core.plugins import PluginRegistry
from qamesh.core.reporting import (
    build_standalone_html_from_store,
    compute_flakiness_from_events,
)
from qamesh.core.reporting.reports import read_evidence_excerpt
from qamesh.core.storage import SQLiteStore, StorageError
from qamesh.dashboard.exporter import render_fallback_html
from qamesh.engines.accessibility import AccessibilityEngineAdapter
from qamesh.engines.api import ApiEngineAdapter
from qamesh.engines.dummy import DummyEngineAdapter
from qamesh.engines.evals import (
    EvalsEngineAdapter,
    normalize_deepeval_payload,
    normalize_promptfoo_payload,
)
from qamesh.engines.evals.models import EvalCaseSpec
from qamesh.engines.evals.normalizers import evaluate_deterministic_cases
from qamesh.engines.explore import (
    ExplorationEngineAdapter,
    ExplorationTrace,
    apply_or_update_healing_proposal,
    compile_trace_to_pytest,
    compile_trace_to_yaml,
)
from qamesh.engines.explore.models import CapturedExplorationStep, HealingProposal
from qamesh.engines.explore.visual_qa import (
    UnsupportedPNGError,
    compare_png_screenshots,
    decode_png_rgba,
)
from qamesh.engines.k6 import K6EngineAdapter
from qamesh.engines.mobilewright import MobilewrightEngineAdapter, MobilewrightEngineOptions
from qamesh.engines.playwright import PlaywrightEngineAdapter


def _build_minimal_png(
    *,
    width: int,
    height: int,
    color_type: int,
    rows: list[bytes],
    trns: bytes | None = None,
) -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + ctype + data + struct.pack("!I", crc)

    raw = b"".join(b"\x00" + r for r in rows)
    ihdr = struct.pack("!IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    parts = [b"\x89PNG\r\n\x1a\n", _chunk(b"IHDR", ihdr)]
    if trns is not None:
        parts.append(_chunk(b"tRNS", trns))
    parts.append(_chunk(b"IDAT", zlib.compress(raw)))
    parts.append(_chunk(b"IEND", b""))
    return b"".join(parts)


def test_http_security_host_origin_and_wildcard_edge_cases() -> None:
    assert is_loopback_host("127.0.0.8")
    assert is_loopback_host("::ffff:127.0.0.1")
    assert not is_loopback_host("127.0.0.8.evil.com")

    # Malformed Host headers must fail closed
    assert not is_allowed_host("localhost@evil.com", bound_host="127.0.0.1")
    assert not is_allowed_host("[::1]evil", bound_host="127.0.0.1")
    assert not is_allowed_host("127.0.0.1/admin", bound_host="127.0.0.1")

    # Concrete non-loopback binds do NOT implicitly trust arbitrary Host: localhost
    assert not is_allowed_host("localhost:8400", bound_host="10.20.30.40")
    assert is_allowed_host("10.20.30.40:8400", bound_host="10.20.30.40")

    # Wildcard 0.0.0.0 with explicit extra_allowed_hosts must NOT allow arbitrary hosts
    assert not is_allowed_host(
        "attacker.example:8400",
        bound_host="0.0.0.0",
        extra_allowed_hosts=("qa.internal",),
    )
    assert is_allowed_host(
        "qa.internal:8400",
        bound_host="0.0.0.0",
        extra_allowed_hosts=("qa.internal",),
    )

    # Origin validation rejects userinfo, path, wrong port, or wrong host
    assert not is_allowed_origin(
        "https://localhost@evil.com",
        host_header="localhost:8400",
        bound_host="127.0.0.1",
    )
    assert not is_allowed_origin(
        "http://localhost:8400/evil",
        host_header="localhost:8400",
        bound_host="127.0.0.1",
    )
    assert not is_allowed_origin(
        "http://localhost:9999",
        host_header="localhost:8400",
        bound_host="127.0.0.1",
    )
    assert is_allowed_origin(
        "http://localhost:8400",
        host_header="localhost:8400",
        bound_host="127.0.0.1",
    )


def test_secret_redaction_extended_tokens_and_mobilewright_header_crlf() -> None:
    sample = (
        "JWT eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig123456789 "
        'Cookie: "session=secret_cookie_val" '
        "X-API-Token: api_tok_val_111 "
        "X-AMZ-Security-Token: aws_sess_tok_222 "
        "URL https://only_user_token@hooks.example.com/path "
        "Slack https://hooks.slack.com/services/T000/B000/XYZSECRET "
        "Normal prose: Basic usage guide"
    )
    red = redact_text(sample)
    for leaked in (
        "eyJhbGciOiJIUzI1NiJ9",
        "secret_cookie_val",
        "api_tok_val_111",
        "aws_sess_tok_222",
        "only_user_token",
        "XYZSECRET",
    ):
        assert leaked not in red
    assert "Basic usage guide" in red
    assert redact_text(red) == red

    nested = redact_secrets({"private_token": "ptok-999", "label": "safe"})
    assert nested["private_token"] == "***REDACTED***"
    assert nested["label"] == "safe"

    with pytest.raises(ValueError, match="CR/LF/NUL"):
        MobilewrightEngineOptions(ws_headers={"Authorization": "Bearer abc\r\nX-Evil: 1"})


def test_execution_policy_closed_command_overrides_and_url_schemes() -> None:
    policy = ExecutionPolicy()
    for bad_key in (
        "ts_args",
        "k6_args",
        "pa11y_args",
        "promptfoo_args",
        "promptfoo_config",
        "pytest_args",
        "playwright_config",
        "mobilewright_config",
        "axe_script_path",
        "inline_script",
        "channel",
        "env",
    ):
        with pytest.raises(PermissionDeniedError):
            policy.validate_options_override({"nested": {bad_key: "override"}})

    with pytest.raises(ExecutionPolicyError, match="Unsafe URL scheme"):
        policy.validate_url_scheme("file:///etc/passwd")
    with pytest.raises(ExecutionPolicyError, match="Unsafe URL scheme"):
        policy.validate_url_scheme("javascript:alert(1)")
    policy.validate_url_scheme("https://example.com/app")
    policy.validate_url_scheme("ws://127.0.0.1:9321", allow_ws=True)
    policy.validate_url_scheme("/relative/path")


def test_healing_state_machine_and_safe_selector_literal_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proposals_file = tmp_path / "healing-proposals.json"
    prop = HealingProposal(
        proposal_id="hp_fix_1",
        target_step_index=1,
        target_test="test_checkout",
        original_selector="#old-btn",
        proposed_selector='[data-testid="new\'btn"]',
        confidence=0.92,
        strategy="attribute_similarity",
        rationale="Updated button testid",
        patch_diff='- #old-btn\n+ [data-testid="new\'btn"]',
    )
    proposals_file.write_text(
        json.dumps({"healing_proposals": [prop.model_dump(mode="json")]}),
        encoding="utf-8",
    )

    test_src = tmp_path / "test_flow.py"
    orig_test_code = (
        '# comment referencing "#old-btn"\n'
        "def test_flow(page):\n"
        '    page.locator("#old-btn-extra").hover()\n'
        '    page.locator("#old-btn").click()\n'
    )
    test_src.write_text(orig_test_code, encoding="utf-8")

    # Caller-supplied approved=True alone without out-of-band token MUST fail
    with pytest.raises(PermissionDeniedError, match="Trusted human authorization"):
        apply_or_update_healing_proposal(
            proposal_file=proposals_file,
            root_dir=tmp_path,
            proposal_id="hp_fix_1",
            target_file=test_src,
            approved=True,
        )

    monkeypatch.setenv("QAMESH_APPROVAL_TOKEN", "trusted-unit-secret")
    monkeypatch.setenv("QAMESH_APPROVER", "reviewer@qamesh-dev")

    # Direct apply without prior explicit review state ('approved') MUST fail
    with pytest.raises(ValueError, match="status='approved'"):
        apply_or_update_healing_proposal(
            proposal_file=proposals_file,
            root_dir=tmp_path,
            proposal_id="hp_fix_1",
            target_file=test_src,
            apply_patch=True,
            approval_token="trusted-unit-secret",
            channel="python",
        )

    # Reject placeholder approver identity
    with pytest.raises(PermissionDeniedError, match="placeholder"):
        apply_or_update_healing_proposal(
            proposal_file=proposals_file,
            root_dir=tmp_path,
            proposal_id="hp_fix_1",
            approval_token="trusted-unit-secret",
            actor="human",
        )

    # Pending -> approved -> tamper detection -> applied -> backup preserved -> reject disallowed
    approved_res = apply_or_update_healing_proposal(
        proposal_file=proposals_file,
        root_dir=tmp_path,
        proposal_id="hp_fix_1",
        approval_token="trusted-unit-secret",
        channel="python",
    )
    assert approved_res["status"] == "approved"
    assert approved_res["approved_by"] == "reviewer@qamesh-dev"
    assert approved_res["approved_channel"] == "python:token"

    # Mutating proposed_selector after review triggers digest mismatch
    raw_doc = json.loads(proposals_file.read_text(encoding="utf-8"))
    raw_doc["healing_proposals"][0]["proposed_selector"] = "#evil-selector"
    proposals_file.write_text(json.dumps(raw_doc), encoding="utf-8")
    with pytest.raises(PermissionDeniedError, match="integrity check failed"):
        apply_or_update_healing_proposal(
            proposal_file=proposals_file,
            root_dir=tmp_path,
            proposal_id="hp_fix_1",
            target_file=test_src,
            apply_patch=True,
            approval_token="trusted-unit-secret",
        )
    # Restore genuine selector & apply cleanly
    raw_doc["healing_proposals"][0]["proposed_selector"] = '[data-testid="new\'btn"]'
    proposals_file.write_text(json.dumps(raw_doc), encoding="utf-8")

    applied_res = apply_or_update_healing_proposal(
        proposal_file=proposals_file,
        root_dir=tmp_path,
        proposal_id="hp_fix_1",
        target_file=test_src,
        apply_patch=True,
        approval_token="trusted-unit-secret",
    )
    assert applied_res["status"] == "applied"
    assert applied_res["applied"] is True
    backup_path = Path(str(applied_res["original_backup_path"]))
    assert backup_path.is_file()
    assert backup_path.read_text(encoding="utf-8") == orig_test_code

    updated_src = test_src.read_text(encoding="utf-8")
    # Comment & substring #old-btn-extra stay untouched; exact literal replaced cleanly
    assert '# comment referencing "#old-btn"' in updated_src
    assert "#old-btn-extra" in updated_src
    assert json.dumps('[data-testid="new\'btn"]') in updated_src
    ast.parse(updated_src)

    with pytest.raises(ValueError, match="terminal status 'applied'"):
        apply_or_update_healing_proposal(
            proposal_file=proposals_file,
            root_dir=tmp_path,
            decision="rejected",
            proposal_id="hp_fix_1",
        )

    # Generated destination path restrictions block protected dirs & non-test filenames
    with pytest.raises(ValueError):
        validate_generated_test_destination(
            "src/evil.py",
            root_dir=tmp_path,
            draft_format="pytest",
        )
    with pytest.raises(ValueError):
        validate_generated_test_destination(
            "tests/helper_utils.py",
            root_dir=tmp_path,
            draft_format="pytest",
        )
    valid_dest = validate_generated_test_destination(
        "tests/generated/test_clean_flow.py",
        root_dir=tmp_path,
        draft_format="pytest",
    )
    assert valid_dest == (tmp_path / "tests" / "generated" / "test_clean_flow.py").resolve()


def test_subprocess_large_output_no_deadlock_and_lock_edge_cases(tmp_path: Path) -> None:
    big_script = tmp_path / "big_out.py"
    big_script.write_text(
        "import sys; sys.stdout.write('X' * 150000); sys.stderr.write('Y' * 150000)",
        encoding="utf-8",
    )
    proc = run_managed_subprocess([sys.executable, str(big_script)], timeout_seconds=10.0)
    assert proc.returncode == 0
    assert len(proc.stdout) == 150000
    assert "Y" * 150000 in proc.stderr

    lock_dir = tmp_path / "locks"
    mgr = SessionLockManager(lock_dir=lock_dir)
    prefix = "playwright:" + ("a" * 90)
    res_a = prefix + "_alpha"
    res_b = prefix + "_beta"
    assert mgr._lock_path(res_a) != mgr._lock_path(res_b)

    # Empty (0-byte) corrupt lock file recovers immediately; aged corrupt file recovers too
    empty_path = mgr._lock_path("empty_corrupt_res")
    assert empty_path is not None
    empty_path.parent.mkdir(parents=True, exist_ok=True)
    empty_path.write_text("", encoding="utf-8")
    mgr.acquire("empty_corrupt_res", "owner_empty")
    mgr.release("empty_corrupt_res", "owner_empty")

    corrupt_path = mgr._lock_path("corrupt_res")
    assert corrupt_path is not None
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_text("{not-json", encoding="utf-8")
    old_mtime = time.time() - 2.0
    os.utime(corrupt_path, (old_mtime, old_mtime))
    mgr.acquire("corrupt_res", "owner1")
    # Re-entrant hold refcounting
    mgr.acquire("corrupt_res", "owner1")
    mgr.release("corrupt_res", "owner1")
    assert mgr.current_owner("corrupt_res") == "owner1"
    mgr.release("corrupt_res", "owner1")
    assert mgr.current_owner("corrupt_res") is None

    # Foreign hostname lock with plausible local PID must NOT be unlinked as dead-local
    foreign_path = mgr._lock_path("foreign_res")
    assert foreign_path is not None
    foreign_path.write_text(
        json.dumps({"owner_id": "remote_owner", "pid": 999999, "hostname": "other-host-xyz"}),
        encoding="utf-8",
    )
    with pytest.raises(SessionLockError):
        mgr.acquire("foreign_res", "local_owner")
    foreign_path.unlink(missing_ok=True)


def test_sqlite_recovery_pruning_and_adapter_reentrancy_and_warn_metadata(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "rel.db")
    store.initialize()
    try:
        old_time = (datetime.now(UTC) - timedelta(seconds=120)).replace(tzinfo=None)
        stale_run = RunRecord(
            run_id="stale_naive_host",
            project_name="p",
            engines=["dummy"],
            status=RunStatus.RUNNING,
            started_at=old_time,
            metadata={
                "pid": os.getpid(),
                "hostname": "remote-worker-host",
                "deadline_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        )
        store.create_run(stale_run)
        recovered = store.recover_stale_runs(max_age_seconds=30.0)
        assert [r.run_id for r in recovered] == ["stale_naive_host"]
        assert recovered[0].status == RunStatus.INTERRUPTED

        # Upsert event prunes stale removed evidence refs
        ev_v1 = EventSchemaV1(
            event_id="ev_prune",
            run_id="stale_naive_host",
            trace_id=stale_run.trace_id,
            engine_name="dummy",
            layer=LayerType.CORE,
            suite_name="s",
            test_case="t_prune",
            status=EventStatus.PASSED,
            evidence=[EvidenceRef(evidence_id="ref_old", kind=EvidenceKind.LOG, path="a.log")],
        )
        store.save_events([ev_v1])
        assert store.get_evidence("ref_old") is not None

        ev_v2 = ev_v1.model_copy(
            update={
                "evidence": [
                    EvidenceRef(evidence_id="ref_new", kind=EvidenceKind.LOG, path="b.log")
                ]
            }
        )
        store.save_events([ev_v2], upsert=True)
        assert store.get_evidence("ref_old") is None
        assert store.get_evidence("ref_new") is not None
    finally:
        store.close()

    # Re-entrant setup/teardown across all 8 adapters
    ctx = EngineContext(
        run_id="reentrant",
        trace_id="a" * 32,
        project_name="p",
        environment="test",
        artifacts_dir=tmp_path / "art",
    )
    for adapter in (
        DummyEngineAdapter(),
        ApiEngineAdapter(),
        PlaywrightEngineAdapter(),
        MobilewrightEngineAdapter(),
        AccessibilityEngineAdapter(),
        K6EngineAdapter(),
        EvalsEngineAdapter(),
        ExplorationEngineAdapter(),
    ):
        adapter.setup(ctx)
        adapter.setup(ctx)
        adapter.teardown(ctx)
        assert adapter._setup_depth == 1
        adapter.teardown(ctx)
        with pytest.raises(RuntimeError, match="before setup"):
            adapter.execute(ExecutionRequest(run_id="r", trace_id="a" * 32, options={}), ctx)


def test_runner_warn_events_metadata_and_storage_resilience(tmp_path: Path) -> None:
    class _WarnAdapter:
        @property
        def metadata(self) -> EngineMetadata:
            return EngineMetadata(
                name="warn_eng",
                version="1.0",
                layer=LayerType.CORE,
                description="Warn adapter",
            )

        def validate_config(self, config: dict[str, Any]) -> None:
            return None

        def setup(self, context: EngineContext) -> None:
            return None

        def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
            ev = EventSchemaV1(
                run_id=request.run_id,
                trace_id=request.trace_id,
                engine_name="warn_eng",
                layer=LayerType.CORE,
                suite_name=request.suite_name,
                test_case="warn_case",
                status=EventStatus.WARN,
            )
            context.emit(ev)
            return EngineResult(
                engine_name="warn_eng", status=RunStatus.PASSED, events=[ev], exit_code=0
            )

        def teardown(self, context: EngineContext) -> None:
            return None

    from qamesh.core.plugins.hookspecs import hookimpl

    class _PluginImpl:
        @hookimpl
        def qamesh_register_engines(self) -> list[Any]:
            return [_WarnAdapter()]

    class _DummyPluginImpl:
        @hookimpl
        def qamesh_register_engines(self) -> list[Any]:
            return [DummyEngineAdapter()]

    class _FlakyCrashStore(SQLiteStore):
        def save_events(self, events: Any, *, upsert: bool = False) -> None:
            if any(ev.status == EventStatus.ERROR for ev in events):
                raise StorageError("simulated disk full on emergency crash persist")
            super().save_events(events, upsert=upsert)

    reg = PluginRegistry()
    reg.register_plugin(_PluginImpl(), name="warn_eng")
    reg.register_plugin(_DummyPluginImpl(), name="dummy")
    cfg = QAMeshConfig(
        project_name="warn-proj",
        storage=StorageConfig(sqlite_path=tmp_path / "w.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "wart"),
    )
    store = SQLiteStore(cfg.storage.sqlite_path)
    try:
        run, _ = ExecutionRunner(config=cfg, registry=reg, store=store).run(engines=["warn_eng"])
        assert run.status == RunStatus.PASSED
        assert run.metadata.get("warn_events") == 1
    finally:
        store.close()

    # Emergency crash event storage failure must not crash finalize / update_run
    flaky_store = _FlakyCrashStore(tmp_path / "w_flaky.db")
    try:
        crash_run, _ = ExecutionRunner(config=cfg, registry=reg, store=flaky_store).run(
            engines=["dummy"],
            engine_options_override={"dummy": {"scenario": "error"}},
        )
        assert crash_run.status == RunStatus.ERROR
    finally:
        flaky_store.close()


def test_compiler_png_trns_evals_trace_flakiness_and_html_parity(tmp_path: Path) -> None:
    # 1. Compiler multiline comments & select/press + ast.parse validation
    trace = ExplorationTrace(
        target_url="https://app.test/home",
        persona="qa_bot",
        visited_urls=["https://app.test/done"],
        steps=[
            CapturedExplorationStep(
                step_index=1,
                persona="qa_bot",
                url_before="https://app.test/home",
                url_after="https://app.test/home",
                action="select",
                selector="#country",
                fallback_selectors=["[name='country']\nline2-comment"],
                value="IN",
            ),
            CapturedExplorationStep(
                step_index=2,
                persona="qa_bot",
                url_before="https://app.test/home",
                url_after="https://app.test/done",
                action="press",
                selector="#submit",
                value="Enter",
            ),
        ],
    )
    py_code = compile_trace_to_pytest(trace)
    ast.parse(py_code)
    assert ".first.select_option(" in py_code
    assert ".first.press(" in py_code
    assert "line2-comment" in py_code
    yml_code = compile_trace_to_yaml(trace)
    assert "action: select" in yml_code
    assert "action: press" in yml_code

    # 2. PNG tRNS decoding on RGB (color_type=2) & Grayscale (color_type=0)
    rgb_png = _build_minimal_png(
        width=2,
        height=1,
        color_type=2,
        rows=[bytes([10, 20, 30, 40, 50, 60])],
        trns=struct.pack("!HHH", 10, 20, 30),
    )
    w, h, rgba = decode_png_rgba(rgb_png) or (0, 0, bytearray())
    assert (w, h) == (2, 1)
    assert list(rgba) == [10, 20, 30, 0, 40, 50, 60, 255]

    gray_png = _build_minimal_png(
        width=2,
        height=1,
        color_type=0,
        rows=[bytes([77, 88])],
        trns=struct.pack("!H", 77),
    )
    gw, gh, grgba = decode_png_rgba(gray_png) or (0, 0, bytearray())
    assert (gw, gh) == (2, 1)
    assert list(grgba) == [77, 77, 77, 0, 88, 88, 88, 255]

    # 3. Evals min_score=None, min_score=0.0, DeepEval bool/0 guard, Promptfoo list, LLM threshold
    det_recs = evaluate_deterministic_cases(
        [
            EvalCaseSpec(name="use_default", prompt="p", metrics={"m": 0.85}),
            EvalCaseSpec(name="zero_min", prompt="p", metrics={"m": 0.05}, min_score=0.0),
        ],
        default_threshold=0.9,
    )
    assert det_recs[0].passed is False
    assert det_recs[1].passed is True

    de_recs = normalize_deepeval_payload(
        [{"name": "de", "input": 0, "metricsData": [{"name": "faith", "score": True}]}],
        default_threshold=0.7,
    )
    assert de_recs[0].prompt == "0"
    assert de_recs[0].metrics[0].score == 0.0

    pf_recs = normalize_promptfoo_payload(
        [
            {
                "score": 0.4,
                "gradingResult": {"componentResults": [{"score": 0.4}]},
            }
        ],
        default_threshold=0.7,
    )
    assert pf_recs[0].passed is False

    class _FakeLLM:
        @property
        def metadata(self) -> ProviderMetadata:
            return ProviderMetadata(name="fake_llm", version="1.0", description="Fake LLM")

        def validate_config(self, config: dict[str, Any]) -> None:
            return None

        def complete(
            self, request: Any, *, config: dict[str, Any] | None = None
        ) -> LLMCompletionResponse:
            return LLMCompletionResponse(
                text='{"score": 0.2, "passed": true, "reason": "contradictory"}',
                provider_name="fake_llm",
                model="fake-1",
            )

    eval_adapter = EvalsEngineAdapter()
    eval_ctx = EngineContext(
        run_id="e1",
        trace_id="b" * 32,
        project_name="p",
        environment="test",
        artifacts_dir=tmp_path / "eval_art",
        ai_providers={"fake": (_FakeLLM(), {})},
    )
    eval_adapter.setup(eval_ctx)
    eval_res = eval_adapter.execute(
        ExecutionRequest(
            run_id="e1",
            trace_id="b" * 32,
            options={
                "mode": "llm_provider",
                "ai_provider": "fake",
                "pass_threshold": 0.7,
                "cases": [{"name": "judge_case", "prompt": "hi", "actual_output": "hello"}],
            },
        ),
        eval_ctx,
    )
    assert eval_res.events[0].status == EventStatus.FAILED

    # 4. W3C tracestate merge + fallback HTML escaping + standalone integrity + WARN flakiness
    merged_ts = merge_tracestate("congo=t61rcWkgMzE,qamesh=run:old", "qamesh=run:new")
    assert merged_ts == "qamesh=run:new,congo=t61rcWkgMzE"
    injected = inject_traceparent_headers(
        {"tracestate": "rojo=00f067aa"},
        "a" * 32,
        "b" * 16,
        tracestate="qamesh=run:r1",
    )
    assert "rojo=00f067aa" in injected["tracestate"]
    assert "qamesh=run:r1" in injected["tracestate"]
    parsed_ctx = extract_traceparent(
        {"TRACEPARENT": injected["traceparent"], "TraceState": "rojo=1"}
    )
    assert parsed_ctx is not None and parsed_ctx.tracestate == "rojo=1"

    warn_ev = EventSchemaV1(
        run_id="rw1",
        trace_id="a" * 32,
        engine_name="dummy",
        layer=LayerType.CORE,
        suite_name="s",
        test_case="warn_stable",
        status=EventStatus.PASSED,
    )
    warn_ev2 = warn_ev.model_copy(update={"event_id": "w2", "status": EventStatus.WARN})
    flake = compute_flakiness_from_events([warn_ev, warn_ev2], runs_analyzed=2)
    assert flake.insights[0].classification == "insufficient_history"

    escaped_fb = render_fallback_html("<script>x</script>", "<h1>head</h1>", "<p>ok</p>")
    assert "<script>x</script>" not in escaped_fb
    assert "&lt;script&gt;x&lt;/script&gt;" in escaped_fb

    store = SQLiteStore(tmp_path / "html.db")
    store.initialize()
    try:
        art = tmp_path / "html_art"
        art.mkdir()
        tampered = art / "tampered.log"
        tampered.write_text("tampered content", encoding="utf-8")
        r_old = RunRecord(
            run_id="r_old_target",
            project_name="html",
            engines=["dummy"],
            status=RunStatus.FAILED,
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            total_events=1,
            failed_events=1,
        )
        store.create_run(r_old)
        store.save_events(
            [
                EventSchemaV1(
                    run_id=r_old.run_id,
                    trace_id=r_old.trace_id,
                    engine_name="dummy",
                    layer=LayerType.CORE,
                    suite_name="s",
                    test_case="bad_sha",
                    status=EventStatus.FAILED,
                    evidence=[
                        EvidenceRef(
                            kind=EvidenceKind.LOG,
                            path=str(tampered),
                            media_type="text/plain",
                            sha256="0" * 64,
                        )
                    ],
                )
            ]
        )
        html_out = build_standalone_html_from_store(
            store,
            run_id="r_old_target",
            limit=1,
            artifacts_dir=art,
            root_dir=tmp_path,
        )
        assert "INTEGRITY MISMATCH" in html_out
        assert '"r_old_target"' in html_out
    finally:
        store.close()


def test_post_remediation_lock_ownership_http_redaction_visual_and_lifecycle_units(
    tmp_path: Path,
) -> None:
    import socket
    import threading

    from qamesh.core.plugins.hookspecs import hookimpl

    # 1. Wildcard HTTP security + dev-only allow_insecure_remote + empty-Origin MCP compat
    with pytest.raises(ValueError, match="Host allowlist"):
        validate_http_bind_security(host="0.0.0.0", auth_token="t")
    with pytest.raises(ValueError, match="Host allowlist"):
        validate_http_bind_security(host="::", allow_insecure_remote=True, allowed_hosts=())
    with pytest.raises(ValueError, match="restricted to local/development"):
        validate_http_bind_security(
            host="0.0.0.0",
            allow_insecure_remote=True,
            allowed_hosts=("qa.internal",),
            environment="production",
        )
    assert (
        validate_http_bind_security(
            host="0.0.0.0",
            allow_insecure_remote=True,
            allowed_hosts=("qa.internal",),
            environment="local",
        )
        is None
    )
    assert is_allowed_host("rebind.evil:8400", bound_host="0.0.0.0") is False
    assert is_allowed_origin(None, host_header="qa.internal:8400", bound_host="0.0.0.0") is True

    # 2. Strict SessionLock release never deletes corrupt/unknown/remote/different-PID locks
    lock_dir = tmp_path / "strict_locks"
    mgr = SessionLockManager(lock_dir=lock_dir)
    for res_id, raw_content in (
        ("corrupt_rel", "{not-valid-json"),
        ("no_owner_rel", json.dumps({"pid": os.getpid(), "hostname": "any"})),
        (
            "remote_rel",
            json.dumps({"owner_id": "op1", "pid": os.getpid(), "hostname": "remote-host-abc"}),
        ),
        (
            "wrong_pid_rel",
            json.dumps(
                {
                    "owner_id": "op1",
                    "pid": os.getpid() + 12345,
                    "hostname": socket.gethostname(),
                }
            ),
        ),
    ):
        lp = mgr._lock_path(res_id)
        assert lp is not None
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(raw_content, encoding="utf-8")
        with pytest.raises(SessionLockError):
            mgr.release(res_id, "op1")
        assert lp.is_file(), f"Lock '{res_id}' must NOT be deleted on failed release"

    # Concurrent file replacement protects newer owner lock
    mgr.acquire("swap_res", "owner_a")
    swap_path = mgr._lock_path("swap_res")
    assert swap_path is not None
    swap_path.write_text(
        json.dumps(
            {
                "lock_id": "different-nonce",
                "resource_id": "swap_res",
                "owner_id": "owner_a",
                "pid": os.getpid(),
                "hostname": socket.gethostname(),
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(SessionLockError, match="replaced"):
        mgr.release("swap_res", "owner_a")
    assert swap_path.is_file()

    # 3. Displayed evidence path redaction keeps internal path intact for file reading
    sec_dir = tmp_path / "artifacts"
    sec_dir.mkdir()
    secret_file = (
        sec_dir / "fetch_api_key=leak_ak_999&token=leak_tok_888_sk-liveSecret1234567890.log"
    )
    secret_file.write_text("Bearer inside-file-jwt-111", encoding="utf-8")
    ev_sec = EventSchemaV1(
        run_id="r_path_red",
        trace_id="a" * 32,
        engine_name="api",
        layer=LayerType.API,
        suite_name="sec",
        test_case="path_leak",
        status=EventStatus.FAILED,
        evidence=[
            EvidenceRef(kind=EvidenceKind.LOG, path=str(secret_file), media_type="text/plain")
        ],
    )
    internal_copy = redact_event(ev_sec)
    assert internal_copy.evidence[0].path == str(secret_file)
    display_copy = redact_event(ev_sec, sanitize_paths=True)
    for leaked in ("leak_ak_999", "leak_tok_888", "sk-liveSecret1234567890"):
        assert leaked not in display_copy.evidence[0].path
        assert leaked not in redact_path(str(secret_file))
    excerpt = read_evidence_excerpt(
        internal_copy.evidence[0],
        root_dir=tmp_path,
        allowed_dirs=(sec_dir, tmp_path),
    )
    assert excerpt.exists is True
    assert excerpt.excerpt is not None and "inside-file-jwt-111" not in excerpt.excerpt
    assert all(
        s not in excerpt.path for s in ("leak_ak_999", "leak_tok_888", "sk-liveSecret1234567890")
    )

    # 4. Visual QA unsupported PNG formats & decompression bombs fail explicitly
    base_good = _build_minimal_png(
        width=2, height=1, color_type=2, rows=[bytes([1, 2, 3, 4, 5, 6])]
    )
    base_good_path = tmp_path / "good.png"
    base_good_path.write_bytes(base_good)

    interlaced_ihdr = struct.pack("!IIBBBBB", 2, 1, 8, 2, 0, 0, 1)

    def _mk_chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + ctype + data + struct.pack("!I", crc)

    interlaced_png = (
        b"\x89PNG\r\n\x1a\n"
        + _mk_chunk(b"IHDR", interlaced_ihdr)
        + _mk_chunk(b"IDAT", zlib.compress(b"\x00" + bytes(6)))
        + _mk_chunk(b"IEND", b"")
    )
    with pytest.raises(UnsupportedPNGError, match="interlace"):
        decode_png_rgba(interlaced_png)
    cmp_interlaced = compare_png_screenshots(interlaced_png, base_good_path)
    assert cmp_interlaced["compared"] is False
    assert cmp_interlaced["unsupported_format"] is True

    # Decompression bomb (IDAT expands far past expected 1x1 scanline length)
    bomb_ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    bomb_png = (
        b"\x89PNG\r\n\x1a\n"
        + _mk_chunk(b"IHDR", bomb_ihdr)
        + _mk_chunk(b"IDAT", zlib.compress(b"\x00" * 50000))
        + _mk_chunk(b"IEND", b"")
    )
    with pytest.raises(UnsupportedPNGError, match="decompression bomb"):
        decode_png_rgba(bomb_png)

    # Identical non-PNG JPEG bytes must NEVER falsely pass visual SHA shortcut
    fake_jpg = tmp_path / "fake.png"
    fake_jpg.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 40)
    cmp_fake = compare_png_screenshots(fake_jpg.read_bytes(), fake_jpg)
    assert cmp_fake["compared"] is False
    assert cmp_fake["unsupported_format"] is True

    # 5. Blocked setup stalling past cancel grace skips concurrent teardown & freezes late events
    order: list[str] = []
    release_stall = threading.Event()

    class _StallSetupAdapter:
        @property
        def metadata(self) -> EngineMetadata:
            return EngineMetadata(
                name="stall_setup", version="1.0", layer=LayerType.CORE, description="Stall"
            )

        def validate_config(self, config: dict[str, Any]) -> None:
            return None

        def setup(self, context: EngineContext) -> None:
            order.append("setup_start")
            release_stall.wait(timeout=2.0)
            context.emit(
                EventSchemaV1(
                    run_id=context.run_id,
                    trace_id=context.trace_id,
                    engine_name="stall_setup",
                    layer=LayerType.CORE,
                    suite_name="s",
                    test_case="late_after_finalize",
                    status=EventStatus.PASSED,
                )
            )
            order.append("setup_end")

        def execute(self, request: ExecutionRequest, context: EngineContext) -> EngineResult:
            return EngineResult(
                engine_name="stall_setup", status=RunStatus.PASSED, events=[], exit_code=0
            )

        def teardown(self, context: EngineContext) -> None:
            order.append("teardown_called")

    class _StallPlugin:
        @hookimpl
        def qamesh_register_engines(self) -> list[Any]:
            return [_StallSetupAdapter()]

    stall_cfg = QAMeshConfig(
        project_name="stall-proj",
        storage=StorageConfig(sqlite_path=tmp_path / "stall.db"),
        execution=ExecutionConfig(artifacts_dir=tmp_path / "stall_art", cancel_grace_seconds=0.15),
    )
    stall_reg = PluginRegistry()
    stall_reg.register_plugin(_StallPlugin(), name="stall_setup")
    stall_store = SQLiteStore(stall_cfg.storage.sqlite_path)
    try:
        stall_run, stall_events = ExecutionRunner(
            config=stall_cfg, registry=stall_reg, store=stall_store
        ).run(engines=["stall_setup"], timeout_seconds=0.2)
        assert stall_run.status == RunStatus.ERROR
        assert any(
            ev.error is not None and ev.error.error_type == "WorkerCancellationTimeoutError"
            for ev in stall_events
        )
        assert "teardown_called" not in order
        # Release blocked thread after finalization -> late event must NOT mutate finalized run/DB
        release_stall.set()
        time.sleep(0.15)
        persisted_after = stall_store.list_events(stall_run.run_id)
        assert not any(ev.test_case == "late_after_finalize" for ev in persisted_after)
    finally:
        release_stall.set()
        stall_store.close()
