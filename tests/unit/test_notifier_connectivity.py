"""Read-only checks for built-in notifier service connectivity."""

from __future__ import annotations

from typing import Any

import pytest

from qamesh.notifiers import connectivity


def test_github_probe_uses_read_only_comments_endpoint_and_discards_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[tuple[str, str, dict[str, str]]] = []

    def fake_request(
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        timeout_seconds: float,
    ) -> tuple[int, Any]:
        requests.append((method, url, headers))
        return 200, [{"body": "private response data"}]

    monkeypatch.setattr(connectivity, "request_json", fake_request)
    result = connectivity.check_notifier_connectivity(
        "github",
        {
            "repository": "community/qamesh",
            "pr_number": 42,
            "token": "github-secret",
        },
    )

    assert requests[0][0] == "GET"
    assert requests[0][1].endswith("/issues/42/comments?per_page=1")
    assert requests[0][2]["Authorization"] == "Bearer github-secret"
    assert result["status"] == "passed"
    assert "private response data" not in str(result)
    assert "github-secret" not in str(result)


def test_github_checks_probe_resolves_environment_and_checks_read_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request: dict[str, Any] = {}

    def fake_request(
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        timeout_seconds: float,
    ) -> tuple[int, Any]:
        request.update(method=method, url=url, headers=headers)
        return 200, {"check_runs": []}

    monkeypatch.setattr(connectivity, "request_json", fake_request)
    monkeypatch.setenv("QAMESH_TEST_TOKEN", "token-secret")
    monkeypatch.setenv("QAMESH_TEST_REPOSITORY", "community/qamesh")
    monkeypatch.setenv("QAMESH_TEST_SHA", "a" * 40)

    result = connectivity.check_notifier_connectivity(
        "github_checks",
        {
            "token_env": "QAMESH_TEST_TOKEN",
            "repository_env": "QAMESH_TEST_REPOSITORY",
            "head_sha_env": "QAMESH_TEST_SHA",
        },
    )

    assert request["method"] == "GET"
    assert request["url"].endswith(f"/commits/{'a' * 40}/check-runs?per_page=1")
    assert request["headers"]["Authorization"] == "Bearer token-secret"
    assert result["status"] == "passed"


@pytest.mark.parametrize(
    ("name", "options", "expected_url"),
    [
        (
            "jira",
            {
                "base_url": "https://example.atlassian.net",
                "project_key": "QA",
                "email": "qa@example.com",
                "api_token": "jira-secret",
            },
            "https://example.atlassian.net/rest/api/3/myself",
        ),
        (
            "testrail",
            {
                "base_url": "https://testrail.example.com",
                "username": "qa@example.com",
                "api_key": "testrail-secret",
                "run_id": 91,
            },
            "https://testrail.example.com/index.php?/api/v2/get_run/91",
        ),
    ],
)
def test_test_management_probes_use_get(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    options: dict[str, Any],
    expected_url: str,
) -> None:
    requests: list[tuple[str, str]] = []

    def fake_request(
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        timeout_seconds: float,
    ) -> tuple[int, Any]:
        requests.append((method, url))
        return 200, {"id": 91}

    monkeypatch.setattr(connectivity, "request_json", fake_request)

    result = connectivity.check_notifier_connectivity(name, options)

    assert requests == [("GET", expected_url)]
    assert result["status"] == "passed"


@pytest.mark.parametrize("name", ["slack", "teams", "xray", "custom_notifier"])
def test_services_without_safe_probe_are_reported_without_requests(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    def reject_request(*args: Any, **kwargs: Any) -> tuple[int, Any]:
        raise AssertionError("unsupported service must not make a request")

    monkeypatch.setattr(connectivity, "request_json", reject_request)

    result = connectivity.check_notifier_connectivity(name, {})

    assert result["status"] == "unsupported"


def test_failed_probe_does_not_echo_transport_details_or_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_request(*args: Any, **kwargs: Any) -> tuple[int, Any]:
        raise RuntimeError("request failed with github-secret")

    monkeypatch.setattr(connectivity, "request_json", fail_request)

    result = connectivity.check_notifier_connectivity(
        "github",
        {
            "repository": "community/qamesh",
            "pr_number": 42,
            "token": "github-secret",
        },
    )

    assert result["status"] == "failed"
    assert result["detail"] == "request_failed"
    assert "github-secret" not in str(result)
