"""Read-only Jira Cloud issue inventory adapter using enhanced JQL search."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

from qamesh.core.reporting.requirements_inventory import (
    RequirementInventory,
    RequirementInventoryItem,
)


class JiraResponse(Protocol):
    def raise_for_status(self) -> None: ...

    def json(self) -> object: ...


class JiraHTTPClient(Protocol):
    def post(self, url: str, *, json: Mapping[str, object]) -> JiraResponse: ...

    def close(self) -> None: ...


class JiraRequirementClient:
    """Fetch Jira project issue metadata without changing Jira issues."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        email: str | None = None,
        http_client: JiraHTTPClient | None = None,
        max_issues: int = 100_000,
        page_size: int = 100,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Jira base URL must be an HTTPS origin without credentials or query")
        if not token.strip():
            raise ValueError("Jira API token cannot be empty")
        if not 1 <= max_issues <= 100_000 or not 1 <= page_size <= 500:
            raise ValueError("Jira inventory limits are outside their supported bounds")
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._max_issues = max_issues
        self._page_size = page_size
        self._owns_client = http_client is None
        if http_client is None:
            try:
                import httpx
            except ImportError as exc:
                raise RuntimeError("Install qamesh[api] to sync Jira requirements.") from exc
            auth = (email, token) if email else None
            headers = {"Accept": "application/json"}
            if email is None:
                headers["Authorization"] = f"Bearer {token}"
            http_client = cast(
                JiraHTTPClient,
                httpx.Client(
                    follow_redirects=False,
                    timeout=httpx.Timeout(20.0, connect=5.0),
                    headers=headers,
                    auth=auth,
                ),
            )
        assert http_client is not None
        self._http = http_client

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def fetch_inventory(self, project_key: str) -> RequirementInventory:
        """Fetch a complete Jira project snapshot or fail without returning partial coverage."""
        project = project_key.strip().upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,19}", project):
            raise ValueError("Jira project key has invalid characters")
        jql = f'project = "{project}" ORDER BY key ASC'
        endpoint = f"{self.base_url}/rest/api/3/search/jql"
        page_token: str | None = None
        seen_tokens: set[str] = set()
        items: list[dict[str, str]] = []
        while True:
            body: dict[str, object] = {
                "jql": jql,
                "maxResults": self._page_size,
                "fields": ["summary", "status", "project"],
            }
            if page_token is not None:
                body["nextPageToken"] = page_token
            try:
                response = self._http.post(endpoint, json=body)
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:
                raise RuntimeError(
                    "Jira requirements sync failed; no inventory was written."
                ) from exc
            if not isinstance(payload, dict):
                raise ValueError("Jira search response does not contain an issues array")
            payload = cast(dict[str, Any], payload)
            issues = payload.get("issues")
            if not isinstance(issues, list):
                raise ValueError("Jira search response does not contain an issues array")
            issues = cast(list[Any], issues)
            for raw_issue in issues:
                if not isinstance(raw_issue, dict):
                    raise ValueError("Jira search response contains an invalid issue record")
                issue = cast(dict[str, Any], raw_issue)
                if not isinstance(issue.get("key"), str):
                    raise ValueError("Jira search response contains an invalid issue record")
                fields = issue.get("fields", {})
                fields = cast(dict[str, Any], fields) if isinstance(fields, dict) else {}
                status = fields.get("status", {})
                status = cast(dict[str, Any], status) if isinstance(status, dict) else {}
                project_data = fields.get("project", {})
                project_data = (
                    cast(dict[str, Any], project_data) if isinstance(project_data, dict) else {}
                )
                if str(project_data.get("key") or project).upper() != project:
                    raise ValueError("Jira search response returned an issue from another project")
                items.append(
                    {
                        "external_id": issue["key"],
                        "title": str(fields.get("summary") or ""),
                        "status": str(status.get("name") or ""),
                        "project": project,
                    }
                )
                if len(items) > self._max_issues:
                    raise ValueError(
                        f"Jira project exceeds the configured {self._max_issues}-issue limit"
                    )
            is_last = payload.get("isLast") is True
            next_token = payload.get("nextPageToken")
            if is_last:
                break
            if not next_token:
                if payload.get("isLast") is False or len(issues) >= self._page_size:
                    raise ValueError("Jira reported more pages but omitted its continuation token")
                break
            if not isinstance(next_token, str) or next_token in seen_tokens:
                raise ValueError("Jira pagination returned an invalid or repeated page token")
            seen_tokens.add(next_token)
            page_token = next_token

        if not items:
            raise ValueError(f"Jira project '{project}' returned no issues")
        canonical = json.dumps(items, sort_keys=True, separators=(",", ":"))
        return RequirementInventory(
            source=f"jira:{project}",
            synced_at=datetime.now(UTC),
            snapshot_version=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            project=project,
            items=[RequirementInventoryItem.model_validate(item) for item in items],
        )
