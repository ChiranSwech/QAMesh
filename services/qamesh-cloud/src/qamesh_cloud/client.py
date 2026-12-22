"""Metadata-only CI client for pushing one completed local QAMesh run."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from qamesh.core.config import load_config
from qamesh.core.storage import SQLiteStore
from qamesh_cloud.contracts import prepare_run_upload


class HTTPResponse(Protocol):
    status_code: int

    def json(self) -> object: ...


class HTTPClient(Protocol):
    def post(self, url: str, *, json: object, headers: dict[str, str]) -> HTTPResponse: ...

    def close(self) -> None: ...


def _validate_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    local_http = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        (parsed.scheme != "https" and not local_http)
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Cloud endpoint must be HTTPS (local loopback HTTP is allowed for tests)")
    return endpoint.rstrip("/")


def push_run(
    run_id: str,
    *,
    endpoint: str,
    token: str,
    config_path: Path | None = None,
    http_client: HTTPClient | None = None,
) -> bool:
    """Push one sanitized run; return true when the server accepted an identical replay."""
    safe_endpoint = _validate_endpoint(endpoint)
    if not token.startswith("qam_ci_") or len(token) < 40:
        raise ValueError("QAMesh cloud token format is invalid")
    client = http_client
    owns_client = client is None
    if client is None:
        try:
            import httpx
        except ImportError as exc:
            raise RuntimeError("Install qamesh-cloud[client] to push cloud runs") from exc
        client = httpx.Client(
            follow_redirects=False,
            timeout=httpx.Timeout(30.0, connect=5.0),
            verify=True,
        )

    store: SQLiteStore | None = None
    try:
        cfg = load_config(config_path=config_path)
        store = SQLiteStore(cfg.storage.sqlite_path)
        store.initialize()
        run = store.get_run(run_id)
        if run is None:
            raise ValueError(f"Local QAMesh run '{run_id}' was not found")
        events = store.list_events(run_id)
        upload = prepare_run_upload(run, events)
        try:
            response = client.post(
                f"{safe_endpoint}/api/v1/runs",
                json=upload.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
        except Exception as exc:
            raise RuntimeError("Cloud upload request failed; local run was retained") from exc
        if response.status_code == 409:
            raise ValueError("Cloud run ID conflict: the server already has different run content")
        if response.status_code not in {200, 201}:
            raise RuntimeError(
                f"Cloud upload was rejected with HTTP {response.status_code}; "
                "local run was retained"
            )
        try:
            payload = response.json()
        except Exception as exc:
            raise RuntimeError("Cloud upload returned an invalid response") from exc
        if (
            not isinstance(payload, dict)
            or payload.get("run_id") != run_id
            or not isinstance(payload.get("replayed"), bool)
        ):
            raise RuntimeError("Cloud upload returned an invalid response")
        return payload["replayed"]
    finally:
        if store is not None:
            store.close()
        if owns_client and client is not None:
            client.close()


def main() -> None:
    """Console entry point for direct cloud push when used outside `qamesh cloud push`."""
    import argparse

    parser = argparse.ArgumentParser(prog="qamesh-cloud-push")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--endpoint", default=os.environ.get("QAMESH_CLOUD_URL", ""))
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    token = os.environ.get("QAMESH_CLOUD_TOKEN", "")
    if not args.endpoint or not token:
        parser.error("set QAMESH_CLOUD_URL and QAMESH_CLOUD_TOKEN")
    replayed = push_run(args.run_id, endpoint=args.endpoint, token=token, config_path=args.config)
    print("Run already received by QAMesh Cloud." if replayed else "Run uploaded to QAMesh Cloud.")
