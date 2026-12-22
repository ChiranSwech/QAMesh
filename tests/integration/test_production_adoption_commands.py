from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qamesh.cli.app import app
from qamesh.core.events import (
    EventSchemaV1,
    EventStatus,
    EvidenceKind,
    EvidenceRef,
    LayerType,
    RunRecord,
    RunStatus,
    format_traceparent,
    new_span_id,
)
from qamesh.core.importers import ImportContext
from qamesh.core.importers.trx import TRXImporter
from qamesh.core.reporting import build_run_report, load_run_events
from qamesh.core.storage import SQLiteStore, StorageError
from qamesh.core.storage.merge import merge_databases
from qamesh.core.storage.prune import prune_runs
from qamesh.dashboard.exporter import build_run_detail_payload

runner = CliRunner()


def _write_config(root: Path) -> Path:
    config = root / "qamesh.yaml"
    config.write_text(
        'version: "1"\nproject_name: adoption-test\nenvironment: ci\n'
        "storage:\n  sqlite_path: .qamesh/qamesh.db\n",
        encoding="utf-8",
    )
    return config


def _run(run_id: str, trace_id: str, started_at: datetime | None = None) -> RunRecord:
    stamp = started_at or datetime.now(UTC)
    return RunRecord(
        run_id=run_id,
        project_name="adoption-test",
        environment="ci",
        engines=["dummy"],
        status=RunStatus.PASSED,
        trace_id=trace_id,
        started_at=stamp,
        ended_at=stamp,
        total_events=1,
        passed_events=1,
    )


def _event(
    run_id: str,
    trace_id: str,
    engine: str,
    *,
    evidence: list[EvidenceRef] | None = None,
) -> EventSchemaV1:
    stamp = datetime.now(UTC)
    span_id = new_span_id()
    return EventSchemaV1(
        event_id=f"event-{run_id}",
        run_id=run_id,
        trace_id=trace_id,
        span_id=span_id,
        engine_name=engine,
        layer=LayerType.CORE,
        suite_name="ci",
        test_case=f"{engine}::test_ok",
        status=EventStatus.PASSED,
        started_at=stamp,
        ended_at=stamp,
        evidence=evidence or [],
        metadata={
            "shard_id": engine,
            "correlated_traceparents": [format_traceparent(trace_id, span_id)],
        },
    )


def test_junit_import_is_secure_redacted_and_idempotent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    config = _write_config(tmp_path)
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    xml = report_dir / "junit.xml"
    xml.write_text(
        """<testsuites><testsuite name="backend" timestamp="2025-01-01T00:00:00Z">
          <testcase classname="api.Checkout" name="passes" time="0.03" />
          <testcase classname="api.Checkout" name="fails">
            <failure message="password=secret-pass">Authorization: Bearer abcdefghijk</failure>
          </testcase>
          <testcase classname="api.Checkout" name="errors"><error message="broken" /></testcase>
          <testcase classname="api.Checkout" name="skips">
            <skipped message="not configured" />
          </testcase>
          <testcase classname="api.Checkout" name="expected">
            <skipped type="pytest.xfail" message="known xfail" />
          </testcase>
          <testcase classname="api.Checkout" name="retry" time="0.01">
            <failure message="first" />
          </testcase>
          <testcase classname="api.Checkout" name="retry" time="0.02" />
        </testsuite></testsuites>""",
        encoding="utf-8",
    )

    preview = runner.invoke(
        app,
        [
            "import",
            "--format",
            "junit",
            "--input",
            "reports/**/*.xml",
            "--suite",
            "api",
            "--run-id",
            "ci-42",
            "--dry-run",
            "--config",
            str(config),
        ],
    )
    assert preview.exit_code == 0, preview.output
    assert "7 events" in preview.output
    assert not (tmp_path / ".qamesh" / "qamesh.db").exists()

    imported = runner.invoke(
        app,
        [
            "import",
            "--format",
            "junit",
            "--input",
            "reports/**/*.xml",
            "--suite",
            "api",
            "--run-id",
            "ci-42",
            "--config",
            str(config),
            "--no-fail-on-test-failure",
        ],
    )
    assert imported.exit_code == 0, imported.output
    db = tmp_path / ".qamesh" / "qamesh.db"
    store = SQLiteStore(db)
    store.initialize()
    events = store.list_events("ci-42")
    assert len(events) == 7
    assert [event.status for event in events].count(EventStatus.FAILED) == 2
    assert [event.status for event in events].count(EventStatus.ERROR) == 1
    assert [event.status for event in events].count(EventStatus.SKIPPED) == 1
    assert [event.status for event in events].count(EventStatus.WARN) == 1
    retries = [event for event in events if event.test_case.endswith("::retry")]
    assert [event.metadata["attempt"] for event in retries] == [1, 2]
    assert retries[0].event_id != retries[1].event_id
    failure = next(event for event in events if event.test_case.endswith("::fails"))
    assert failure.error is not None
    assert "secret-pass" not in failure.error.message
    assert "***REDACTED***" in failure.error.message
    assert "abcdefghijk" not in (failure.error.stack_trace or "")
    store.close()

    repeated = runner.invoke(
        app,
        [
            "import",
            "--format",
            "junit",
            "--input",
            str(xml),
            "--suite",
            "api",
            "--run-id",
            "ci-42",
            "--config",
            str(config),
        ],
    )
    assert repeated.exit_code == 1, repeated.output
    store = SQLiteStore(db)
    store.initialize()
    assert len(store.list_events("ci-42")) == 7
    store.close()

    attached = runner.invoke(
        app,
        [
            "import",
            "--format",
            "junit",
            "--input",
            str(xml),
            "--suite",
            "api",
            "--run-id",
            "ci-attach",
            "--attach-source",
            "--config",
            str(config),
            "--no-fail-on-test-failure",
        ],
    )
    assert attached.exit_code == 0, attached.output
    store = SQLiteStore(db)
    store.initialize()
    for event in store.list_events("ci-attach"):
        assert event.evidence
        assert event.evidence[0].sha256 == hashlib.sha256(xml.read_bytes()).hexdigest()
    store.close()

    export = runner.invoke(
        app,
        [
            "report",
            "export",
            "--config",
            str(config),
            "--single-file",
            "--out",
            str(tmp_path / "release.html"),
            "--event-limit",
            "1",
            "--json",
        ],
    )
    assert export.exit_code == 0, export.output
    export_summary = json.loads(export.output)
    assert export_summary["event_detail_scope"] == "bounded"
    assert export_summary["event_limit_per_run"] == 1
    html = (tmp_path / "release.html").read_text(encoding="utf-8")
    for panel in ("Requirements Traceability", "Cross-Layer", "Accessibility", "Performance"):
        assert panel in html
    assert "Review screenshots and traces" in html


def test_xml_security_and_size_fail_with_code_two(tmp_path: Path) -> None:
    config = _write_config(tmp_path)
    malicious = tmp_path / "unsafe.xml"
    malicious.write_text(
        '<!DOCTYPE testsuite [<!ENTITY x "boom">]><testsuite><testcase name="&x;"/></testsuite>',
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        [
            "import",
            "--format",
            "junit",
            "--input",
            str(malicious),
            "--suite",
            "unsafe",
            "--run-id",
            "unsafe-1",
            "--config",
            str(config),
        ],
    )
    assert result.exit_code == 2
    assert "DTD/entity" in result.output
    assert not (tmp_path / ".qamesh" / "qamesh.db").exists()

    oversized = tmp_path / "oversized.xml"
    oversized.write_text(
        '<testsuite><testcase name="large"><system-out>'
        + ("x" * (1024 * 1024))
        + "</system-out></testcase></testsuite>",
        encoding="utf-8",
    )
    too_large = runner.invoke(
        app,
        [
            "import",
            "--format",
            "junit",
            "--input",
            str(oversized),
            "--suite",
            "unsafe",
            "--run-id",
            "unsafe-size",
            "--max-file-size-mb",
            "1",
            "--config",
            str(config),
        ],
    )
    assert too_large.exit_code == 2
    assert "exceeds the" in too_large.output


def test_trx_import_maps_outcomes_and_missing_times(tmp_path: Path) -> None:
    trx = tmp_path / "results.trx"
    trx.write_text(
        """<TestRun xmlns="urn:test"><TestDefinitions>
          <UnitTest id="a" name="Good"><TestMethod className="Example.Tests" /></UnitTest>
        </TestDefinitions><Results>
          <UnitTestResult testId="a" testName="Good" outcome="Passed" />
          <UnitTestResult testId="b" testName="Skip" outcome="NotExecuted" />
          <UnitTestResult testId="c" testName="Warn" outcome="Inconclusive" />
          <UnitTestResult testId="d" testName="Bad" outcome="Failed"><Output><ErrorInfo>
            <Message>token=verysecretvalue</Message><StackTrace>at Test()</StackTrace>
          </ErrorInfo></Output></UnitTestResult>
        </Results></TestRun>""",
        encoding="utf-8",
    )
    context = ImportContext("trx-run", "1" * 32, "project", "ci", "dotnet")
    result = TRXImporter().parse(trx, context)
    assert [event.status for event in result.events] == [
        EventStatus.PASSED,
        EventStatus.SKIPPED,
        EventStatus.WARN,
        EventStatus.FAILED,
    ]
    failed = result.events[-1]
    assert failed.error is not None
    assert "verysecretvalue" not in failed.error.message
    assert failed.duration_ms == 0


def _make_shard(root: Path, engine: str, trace_id: str, *, artifact: bool = True) -> Path:
    store_dir = root / ".qamesh"
    store_dir.mkdir(parents=True)
    database = store_dir / "qamesh.db"
    evidence: list[EvidenceRef] = []
    if artifact:
        artifact_file = store_dir / "artifacts" / f"run-{engine}" / engine / "capture.txt"
        artifact_file.parent.mkdir(parents=True)
        artifact_file.write_text(f"artifact for {engine}", encoding="utf-8")
        evidence.append(
            EvidenceRef(
                evidence_id=f"evidence-{engine}",
                kind=EvidenceKind.ARTIFACT,
                path=str(artifact_file),
                media_type="text/plain",
                sha256=hashlib.sha256(artifact_file.read_bytes()).hexdigest(),
            )
        )
    store = SQLiteStore(database)
    store.initialize()
    run = _run(f"run-{engine}", trace_id)
    store.create_run(run)
    store.save_events([_event(run.run_id, trace_id, engine, evidence=evidence)])
    store.close()
    return database


def test_merge_is_idempotent_preserves_traces_and_combined_lineage(tmp_path: Path) -> None:
    trace_id = "a" * 32
    shards = [_make_shard(tmp_path / engine, engine, trace_id) for engine in ("web", "api", "k6")]
    output = tmp_path / ".qamesh" / "merged.db"
    result = merge_databases(shards, output, suite="release-42", combined_run=True)
    assert result["events"] == 3
    assert result["runs"] == 4

    merged = SQLiteStore(output)
    merged.initialize()
    events = [
        event for run in merged.list_runs(limit=20) for event in merged.list_events(run.run_id)
    ]
    assert len(events) == 3
    assert {event.trace_id for event in events} == {trace_id}
    combined = next(run for run in merged.list_runs(limit=20) if run.run_id.startswith("merge-"))
    assert combined.metadata["merged_from_runs"] == ["run-api", "run-k6", "run-web"]
    combined_report = build_run_report(combined, load_run_events(merged, combined))
    assert combined_report.decision_support is not None
    assert combined_report.decision_support.release_decision.decision == "GO"
    detail_payload = build_run_detail_payload(merged, combined.run_id)
    assert detail_payload is not None
    assert len(detail_payload["events"]) == 3
    assert len(merged.list_events_by_trace(trace_id)) == 3
    for event in merged.list_events("run-web"):
        ref = event.evidence[0]
        relocated = Path(ref.path)
        assert relocated.is_file()
        assert hashlib.sha256(relocated.read_bytes()).hexdigest() == ref.sha256
    merged.close()

    again = merge_databases(shards, output, suite="release-42", combined_run=True)
    assert again["events"] == 3
    merged = SQLiteStore(output)
    merged.initialize()
    assert len(merged.list_runs(limit=20)) == 4
    assert len(merged.list_events_by_trace(trace_id)) == 3
    merged.close()


def test_corrupt_merge_input_leaves_output_untouched(tmp_path: Path) -> None:
    output = tmp_path / ".qamesh" / "merged.db"
    good = _make_shard(tmp_path / "good", "api", "b" * 32, artifact=False)
    output.parent.mkdir(parents=True)
    output.write_bytes(good.read_bytes())
    before = output.read_bytes()
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not sqlite")
    with pytest.raises(StorageError):
        merge_databases([good, corrupt], output, suite="release")
    assert output.read_bytes() == before


def test_merge_rejects_traversal_evidence_before_replacing_output(tmp_path: Path) -> None:
    database = _make_shard(tmp_path / "unsafe", "api", "c" * 32, artifact=False)
    store = SQLiteStore(database)
    store.initialize()
    event = store.list_events("run-api")[0]
    malicious_ref = EvidenceRef(
        evidence_id="traversal",
        kind=EvidenceKind.ARTIFACT,
        path="../../outside.txt",
        media_type="text/plain",
    )
    store.save_events(
        [event.model_copy(update={"event_id": "event-traversal", "evidence": [malicious_ref]})]
    )
    store.close()
    output = tmp_path / "out" / "merged.db"
    output.parent.mkdir()
    output.write_bytes(database.read_bytes())
    before = output.read_bytes()
    with pytest.raises(StorageError, match="traversal"):
        merge_databases([database], output, suite="release")
    assert output.read_bytes() == before


def test_merge_rejects_symlink_evidence_before_replacing_output(tmp_path: Path) -> None:
    database = _make_shard(tmp_path / "symlink", "api", "e" * 32, artifact=False)
    artifact_dir = database.parent / "artifacts" / "run-api" / "api"
    artifact_dir.mkdir(parents=True)
    external = tmp_path / "private.txt"
    external.write_text("private", encoding="utf-8")
    linked = artifact_dir / "linked.txt"
    try:
        linked.symlink_to(external)
    except OSError:
        pytest.skip("Symlink creation is not available in this test environment")
    store = SQLiteStore(database)
    store.initialize()
    event = store.list_events("run-api")[0]
    symlink_ref = EvidenceRef(
        evidence_id="symlink-evidence",
        kind=EvidenceKind.ARTIFACT,
        path=str(linked),
        media_type="text/plain",
    )
    store.save_events(
        [event.model_copy(update={"event_id": "event-symlink", "evidence": [symlink_ref]})]
    )
    store.close()
    output = tmp_path / "out-symlink" / "merged.db"
    output.parent.mkdir()
    output.write_bytes(database.read_bytes())
    before = output.read_bytes()
    with pytest.raises(StorageError, match="symlink"):
        merge_databases([database], output, suite="release")
    assert output.read_bytes() == before


def test_prune_defaults_to_preview_and_removes_old_runs_and_orphan_dirs(tmp_path: Path) -> None:
    database = tmp_path / ".qamesh" / "qamesh.db"
    artifacts = tmp_path / ".qamesh" / "artifacts"
    artifacts.mkdir(parents=True)
    store = SQLiteStore(database)
    store.initialize()
    old_date = datetime.now(UTC) - timedelta(days=45)
    current_date = datetime.now(UTC)
    for run_id, stamp in (("old-1", old_date), ("old-2", old_date), ("new-1", current_date)):
        store.create_run(_run(run_id, "d" * 32, stamp))
        run_dir = artifacts / run_id
        run_dir.mkdir()
        (run_dir / "data.txt").write_text(run_id, encoding="utf-8")
    store.close()
    (artifacts / "orphaned").mkdir()

    preview = prune_runs(database, artifacts_dir=artifacts, keep_last=1, max_age_days=30)
    assert preview["dry_run"] is True
    assert preview["runs"] == 2
    assert (artifacts / "old-1").is_dir()
    applied = prune_runs(
        database, artifacts_dir=artifacts, keep_last=1, max_age_days=30, dry_run=False
    )
    assert applied["runs"] == 2
    assert applied["artifact_dirs"] == 3
    store = SQLiteStore(database)
    store.initialize()
    assert [run.run_id for run in store.list_runs(limit=20)] == ["new-1"]
    store.close()
    assert not (artifacts / "old-1").exists()
    assert not (artifacts / "orphaned").exists()


def test_merge_and_prune_cli_commands(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    shards = [
        _make_shard(tmp_path / engine, engine, "f" * 32, artifact=False)
        for engine in ("web", "api")
    ]
    output = tmp_path / ".qamesh" / "merged.db"
    merged = runner.invoke(
        app,
        [
            "runs",
            "merge",
            "--input",
            str(shards[0]),
            "--input",
            str(shards[1]),
            "--out",
            str(output),
            "--suite",
            "release-cli",
            "--combined-run",
        ],
    )
    assert merged.exit_code == 0, merged.output
    assert "Combined run: merge-" in merged.output

    config = tmp_path / "merged.yaml"
    config.write_text(
        'version: "1"\nproject_name: cli-test\nstorage:\n  sqlite_path: .qamesh/merged.db\n',
        encoding="utf-8",
    )
    preview = runner.invoke(
        app,
        ["runs", "prune", "--keep-last", "1", "--max-age-days", "0", "--config", str(config)],
    )
    assert preview.exit_code == 0, preview.output
    assert "Would remove" in preview.output
    assert "run(s)" in preview.output

    applied = runner.invoke(
        app,
        [
            "runs",
            "prune",
            "--keep-last",
            "1",
            "--max-age-days",
            "0",
            "--apply",
            "--config",
            str(config),
        ],
    )
    assert applied.exit_code == 0, applied.output
    assert "Removed" in applied.output
