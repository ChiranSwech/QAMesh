# QAMesh Cloud service

This directory contains the separately packaged self-hosted service. The tenant policy is in
`src/qamesh_cloud/tenant.py`; `contracts.py` defines metadata-only run uploads and removes local
evidence paths before serialization. The service keeps run metadata and normalized event payloads
in PostgreSQL. Binary evidence is not uploaded or served by this slice.

`http_service.py` provides an ASGI app factory with health/readiness routes, provider-agnostic OIDC
login and callback routes, signed browser sessions, CSRF-protected logout, membership rechecks, and
audit records. `POST /api/v1/runs` accepts a bounded metadata-only upload, derives organization and
project scope from an active browser membership or a project-scoped CI credential, and returns a
conflict when the same run ID is reused with different content. Identical replays are idempotent. `GET
/api/v1/projects/{project_id}/runs/{run_id}` returns a run only to a current project member. Both
paths use the forced PostgreSQL RLS runtime role. Project managers can create and revoke CI tokens;
plaintext is returned once and only its SHA-256 digest is stored.

Required environment variables are `QAMESH_OIDC_ISSUER`, `QAMESH_OIDC_CLIENT_ID`,
`QAMESH_OIDC_CLIENT_SECRET`, `QAMESH_OIDC_REDIRECT_URI`, `QAMESH_SESSION_SECRET`, and
`QAMESH_ALLOWED_HOSTS`, plus `QAMESH_DATABASE_URL`. `QAMESH_BIND_HOST` and `QAMESH_BIND_PORT`
control the listener. Cookies use HTTPS by default.
Disabling secure cookies is accepted only when the callback host is localhost or loopback.

Apply `migrations/001_tenant_ingestion.sql` with a migration administrator. Create the application
login role separately and grant it membership in the migration's `qamesh_runtime` role. The
application login must not be a superuser or have `BYPASSRLS`; the repository executes every data
transaction as the forced, non-login runtime role. Provision organizations, projects, and active
memberships with an administrative process before inviting users.

Run locally after setting the environment variables:

```bash
uv pip install --python .venv -e "services/qamesh-cloud[server]"
.venv/Scripts/qamesh-cloud
```

For ASGI platforms, use `qamesh_cloud.asgi:create_app_from_env` as an application factory.
`/health/live` is liveness; `/health/ready` checks the applied database schema. Logs and health
responses do not include database errors, OIDC tokens, run evidence, or uploaded payloads.

For CI, install `services/qamesh-cloud[client]`, set `QAMESH_CLOUD_URL` and the project-scoped
`QAMESH_CLOUD_TOKEN`, then run `qamesh cloud push RUN_ID`. The command reads the local SQLite run,
redacts metadata, replaces machine-specific evidence paths with opaque references, and uploads
metadata only. Local history remains available if the upload fails.

A dedicated GitHub Actions job provisions PostgreSQL 16 and runs the runtime-role integration suite.
Wait for that job to pass before treating the database isolation result as verified. Backup and
restore, tenant export and deletion, live identity-provider exchange, hosted artifact privacy, and
hostile cross-tenant HTTP requests remain release gates. Local QAMesh continues to use SQLite without
this package.

Install the optional HTTP/OIDC dependencies and run the cloud foundation tests from the repository
root:

```bash
.venv/Scripts/python.exe -m pip install -e "services/qamesh-cloud[server]"
.venv/Scripts/python.exe -m pytest tests/unit/test_cloud_tenant_policy.py tests/unit/test_cloud_upload_contract.py tests/unit/test_cloud_oidc_adapter.py tests/unit/test_cloud_http_service.py -q
```
