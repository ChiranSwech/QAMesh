"""ASGI factory for running the hosted service with Uvicorn."""

from __future__ import annotations

import os

from qamesh_cloud.http_service import ServiceSettings, create_app
from qamesh_cloud.postgres_repository import PostgresRepository


def create_app_from_env():
    """Create the OIDC and PostgreSQL-backed ASGI application from server environment."""
    return create_app(ServiceSettings.from_env(), PostgresRepository.from_env())


def main() -> None:
    """Run the hosted service with Uvicorn using validated environment settings."""
    try:
        import uvicorn
    except ImportError as exc:
        raise RuntimeError("Install qamesh-cloud[server] to run the hosted service") from exc
    host = os.environ.get("QAMESH_BIND_HOST", "127.0.0.1").strip()
    try:
        port = int(os.environ.get("QAMESH_BIND_PORT", "8000"))
    except ValueError as exc:
        raise ValueError("QAMESH_BIND_PORT must be an integer") from exc
    if not host or not 1 <= port <= 65535:
        raise ValueError("QAMESH_BIND_HOST and QAMESH_BIND_PORT are invalid")
    uvicorn.run(create_app_from_env(), host=host, port=port, proxy_headers=False)


if __name__ == "__main__":
    main()
