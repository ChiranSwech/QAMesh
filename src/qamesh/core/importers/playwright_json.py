"""Importer for Playwright's JSON reporter output."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

from qamesh.core.events import EventSchemaV1, EventStatus
from qamesh.core.importers.base import (
    ImportContext,
    ImportErrorBase,
    ImportResult,
    imported_run,
    next_attempt,
    read_safe_json,
)
from qamesh.core.importers.json_support import (
    make_json_event,
    string_list,
    timestamp_from_milliseconds,
)


def _walk_suites(
    suites: object,
    parent: str = "",
    *,
    depth: int = 0,
) -> Iterator[tuple[dict[str, Any], str]]:
    if depth > 100:
        raise ImportErrorBase("Playwright suite nesting exceeds 100 levels")
    if not isinstance(suites, list):
        return
    for raw_suite in cast(list[Any], suites):
        if not isinstance(raw_suite, dict):
            raise ImportErrorBase("Playwright suite entries must be objects")
        suite = cast(dict[str, Any], raw_suite)
        title = suite.get("title") if isinstance(suite.get("title"), str) else ""
        file_path = suite.get("file") if isinstance(suite.get("file"), str) else ""
        parts = [part for part in (parent, file_path, title) if part]
        hierarchy = " / ".join(dict.fromkeys(parts)) or "playwright"
        yield suite, hierarchy
        yield from _walk_suites(suite.get("suites"), hierarchy, depth=depth + 1)


class PlaywrightJSONImporter:
    """Normalize Playwright test results while keeping retries as separate attempts."""

    format_name = "playwright-json"

    def parse(self, path: Path, context: ImportContext) -> ImportResult:
        raw_payload = read_safe_json(path, max_file_size=context.max_file_size)
        if not isinstance(raw_payload, dict):
            raise ImportErrorBase("Playwright JSON root must contain a suites array")
        payload = cast(dict[str, Any], raw_payload)
        suites = payload.get("suites")
        if not isinstance(suites, list):
            raise ImportErrorBase("Playwright JSON root must contain a suites array")
        suites = cast(list[Any], suites)
        events: list[EventSchemaV1] = []
        for suite, hierarchy in _walk_suites(suites):
            specs = suite.get("specs", [])
            if not isinstance(specs, list):
                raise ImportErrorBase("Playwright specs must be an array")
            for raw_spec in cast(list[Any], specs):
                if not isinstance(raw_spec, dict):
                    raise ImportErrorBase("Playwright spec entries must be objects")
                spec = cast(dict[str, Any], raw_spec)
                if not isinstance(spec.get("title"), str):
                    raise ImportErrorBase("Playwright spec entries must have a title")
                tests = spec.get("tests", [])
                if not isinstance(tests, list):
                    raise ImportErrorBase("Playwright test entries must be an array")
                for raw_test in cast(list[Any], tests):
                    if not isinstance(raw_test, dict):
                        raise ImportErrorBase("Playwright test entries must be objects")
                    test = cast(dict[str, Any], raw_test)
                    project = test.get("projectName", "")
                    project = project.strip() if isinstance(project, str) else ""
                    classname = " / ".join(part for part in (hierarchy, project) if part)
                    test_name = str(spec["title"]).strip()
                    results = test.get("results", [])
                    if not isinstance(results, list):
                        raise ImportErrorBase("Playwright results must be an array")
                    if not results:
                        final_status = str(test.get("status", "skipped")).lower()
                        results = [{"status": final_status, "retry": 0}]
                    for raw_result in cast(list[Any], results):
                        if not isinstance(raw_result, dict):
                            raise ImportErrorBase("Playwright result entries must be objects")
                        result = cast(dict[str, Any], raw_result)
                        raw_status = str(result.get("status", "unknown")).lower()
                        status = {
                            "passed": EventStatus.PASSED,
                            "failed": EventStatus.FAILED,
                            "timedout": EventStatus.ERROR,
                            "interrupted": EventStatus.ERROR,
                            "skipped": EventStatus.SKIPPED,
                        }.get(raw_status)
                        if status is None:
                            raise ImportErrorBase(f"Unsupported Playwright status '{raw_status}'")
                        retry_value = result.get("retry")
                        retry = (
                            retry_value
                            if isinstance(retry_value, int) and retry_value >= 0
                            else None
                        )
                        attempt = (
                            retry + 1
                            if retry is not None
                            else next_attempt(context, classname, test_name)
                        )
                        started = timestamp_from_milliseconds(result.get("startTime"))
                        duration = result.get("duration", 0)
                        duration_ms = float(duration) if isinstance(duration, (int, float)) else 0.0
                        errors = result.get("errors", [])
                        messages = (
                            [
                                str(cast(dict[str, Any], item).get("message", ""))
                                for item in cast(list[Any], errors)
                                if isinstance(item, dict)
                                and cast(dict[str, Any], item).get("message")
                            ]
                            if isinstance(errors, list)
                            else []
                        )
                        attachments = result.get("attachments", [])
                        attachment_names = (
                            [
                                str(cast(dict[str, Any], item).get("name", "attachment"))
                                for item in cast(list[Any], attachments)
                                if isinstance(item, dict)
                            ]
                            if isinstance(attachments, list)
                            else []
                        )
                        events.append(
                            make_json_event(
                                context=context,
                                format_name=self.format_name,
                                suite_name=context.suite_name,
                                classname=classname,
                                name=test_name,
                                attempt=attempt,
                                status=status,
                                source_id=str(test.get("testId") or spec.get("id") or "") or None,
                                started_at=started,
                                duration_ms=duration_ms,
                                tags=string_list(test.get("tags")),
                                metadata={
                                    "playwright_status": raw_status,
                                    "project_name": project,
                                    "repeat_each_index": test.get("repeatEachIndex", 0),
                                    "attachments": attachment_names,
                                },
                                error_type="PlaywrightTimeout"
                                if raw_status == "timedout"
                                else None,
                                error_message="\n".join(messages) if messages else raw_status,
                            )
                        )
                        if len(events) > 500_000:
                            raise ImportErrorBase(
                                "Playwright JSON contains more than 500000 results"
                            )
        if not events:
            raise ImportErrorBase("Playwright JSON contains no test results")
        return ImportResult(run=imported_run(context, events), events=events)
