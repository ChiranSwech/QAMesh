"""Explicit read-only connectivity probes for built-in QAMesh notifiers."""

from __future__ import annotations

import base64
import os
import time
from typing import Any

from qamesh.notifiers.common import request_json
from qamesh.notifiers.github import GitHubNotifierOptions
from qamesh.notifiers.github_checks import GitHubChecksNotifierOptions
from qamesh.notifiers.jira import JiraNotifierOptions
from qamesh.notifiers.testrail import TestRailNotifierOptions


def _result(
    status: str,
    *,
    operation: str,
    detail: str,
    duration_ms: int = 0,
) -> dict[str, Any]:
    return {
        "status": status,
        "operation": operation,
        "detail": detail,
        "duration_ms": duration_ms,
    }


def _resolved(value: str | None, env_name: str) -> str | None:
    result = value or os.environ.get(env_name)
    return result.strip() if result and result.strip() else None


def check_notifier_connectivity(name: str, options: dict[str, Any]) -> dict[str, Any]:
    """Run a single documented GET probe, or report why a safe probe is unavailable.

    The response body is intentionally discarded. This function never calls notifier
    ``notify`` methods and never issues POST, PUT, PATCH, or DELETE requests.
    """
    probe: tuple[str, str, dict[str, str], float] | None = None
    operation = "read_api"

    try:
        if name == "github":
            opts = GitHubNotifierOptions.model_validate(options)
            url = (
                f"{opts.api_base_url.rstrip('/')}/repos/{opts.repository}"
                f"/issues/{opts.pr_number}/comments?per_page=1"
            )
            headers = {
                "Authorization": f"Bearer {opts.token}",
                "Accept": "application/vnd.github+json",
            }
            probe = (url, "GET", headers, opts.timeout_seconds)
        elif name == "github_checks":
            opts = GitHubChecksNotifierOptions.model_validate(options)
            repository = _resolved(opts.repository, opts.repository_env)
            head_sha = _resolved(opts.head_sha, opts.head_sha_env)
            token = _resolved(opts.token, opts.token_env)
            if repository is None or head_sha is None or token is None:
                return _result(
                    "not_run",
                    operation=operation,
                    detail="required_inputs_unavailable",
                )
            url = (
                f"{opts.api_base_url.rstrip('/')}/repos/{repository}"
                f"/commits/{head_sha}/check-runs?per_page=1"
            )
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            probe = (url, "GET", headers, opts.timeout_seconds)
        elif name == "jira":
            opts = JiraNotifierOptions.model_validate(options)
            url = f"{opts.base_url.rstrip('/')}/rest/api/3/myself"
            probe = (url, "GET", opts.auth_headers(), opts.timeout_seconds)
        elif name == "testrail":
            opts = TestRailNotifierOptions.model_validate(options)
            url = f"{opts.base_url.rstrip('/')}/index.php?/api/v2/get_run/{opts.run_id}"
            probe = (
                url,
                "GET",
                {
                    "Authorization": "Basic "
                    + base64.b64encode(f"{opts.username}:{opts.api_key}".encode()).decode("ascii")
                },
                opts.timeout_seconds,
            )
        elif name in {"slack", "teams"}:
            return _result(
                "unsupported",
                operation="webhook_delivery",
                detail="probe_would_send_a_message",
            )
        elif name == "xray":
            return _result(
                "unsupported",
                operation="credential_validation",
                detail="service_requires_post_for_authentication",
            )
        else:
            return _result(
                "unsupported",
                operation="read_api",
                detail="no_builtin_read_only_probe",
            )
    except (TypeError, ValueError):
        return _result(
            "not_run",
            operation=operation,
            detail="configuration_invalid",
        )

    assert probe is not None
    url, method, headers, timeout_seconds = probe
    started = time.perf_counter()
    try:
        request_json(method, url, headers=headers, timeout_seconds=timeout_seconds)
    except Exception:
        duration_ms = round((time.perf_counter() - started) * 1000)
        return _result(
            "failed",
            operation=operation,
            detail="request_failed",
            duration_ms=duration_ms,
        )

    duration_ms = round((time.perf_counter() - started) * 1000)
    return _result(
        "passed",
        operation=operation,
        detail="read_access_confirmed",
        duration_ms=duration_ms,
    )
