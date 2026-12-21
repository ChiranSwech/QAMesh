# QAMesh Cloud service foundation

This directory starts the separately packaged hosted-service foundation. The tenant authorization
contract is implemented in `src/qamesh_cloud/tenant.py`. `src/qamesh_cloud/contracts.py` defines the
first metadata-only run-upload payload and prepares local run data with redaction and opaque
evidence references. Neither contract changes QAMesh's local SQLite behavior or `EventSchemaV1`.

The package is not a deployable service yet. It has no HTTP application, OIDC session handling,
PostgreSQL migrations or row-level security, ingestion endpoint, or private artifact storage. Those
stages must use this fixed tenant context after identity and membership have been verified.

Run the contract tests from the repository root:

```bash
uv run pytest tests/unit/test_cloud_tenant_policy.py -q
uv run pytest tests/unit/test_cloud_upload_contract.py -q
```
