# Hosted Multi-Team Portal Architecture

## Decision

Build the hosted portal as a separately deployed service that consumes QAMesh's existing
`EventSchemaV1` and report contracts. Keep local QAMesh, SQLite, and the current dashboard usable
without a hosted account or network access. Do not expose a workspace SQLite database as a shared
multi-user service.

The current dashboard is a single-workspace report server. Its optional bearer token protects that
workspace; it does not provide user identity, tenant isolation, membership, or per-project roles.
The hosted service must add those controls before it stores or serves team data.

The service now defines a dependency-free `TenantContext` and role policy in
`services/qamesh-cloud/src/qamesh_cloud/tenant.py`, plus a strict metadata-only upload payload in
`contracts.py`. `http_service.py` exposes fixed-callback OIDC, signed browser sessions, live
membership checks, CSRF-protected writes, project credential lifecycle, bounded run ingestion,
authorized run reads, and health/readiness routes. `postgres_repository.py` uses a non-login runtime
role and migration-defined tenant policies. A dedicated GitHub Actions job provisions PostgreSQL
16 and exercises the repository as a separate runtime login. The hosted release remains gated until
that job passes in CI and the live identity-provider and deployment checks below are completed.

The HTTP boundary derives discovery from one configured HTTPS issuer and uses the fixed
`/auth/callback` URI. It asks Authlib to validate the OIDC authorization-code response with PKCE
S256, checks the returned issuer and subject, and keeps only the subject in the QAMesh session.
Memberships are queried again for `/api/me`; roles are never accepted from browser session data.
The session cookie is signed, HTTP-only, same-site Lax, and secure by default. Logout requires a
CSRF token. The application writes redacted login, denial, revocation, logout, credential, and
run-ingest audit entries through its repository boundary.

## Service Shape

Start with a modular monolith under a separate `services/qamesh-cloud/` distribution. It can reuse
the core QAMesh schemas while keeping web, database, identity, and object-storage dependencies out
of the default `qamesh` installation. Deploy one API/web service with PostgreSQL and an S3-compatible
private object store. Add workers only when ingestion or report generation needs asynchronous work.

The existing dashboard UI should consume a hosted API through an adapter. Keep the local API adapter
and the local SQLite mode working. Share presentation components where practical; keep local and
hosted authentication and storage boundaries explicit.

## Identity and Tenant Model

Use an external OpenID Connect identity provider. QAMesh should not implement password storage or
credential recovery. The authenticated identity maps to a QAMesh user and explicit memberships.

Core records:

| Record | Scope and ownership |
| :--- | :--- |
| User | Identity-provider subject and minimal profile fields |
| Organization | Tenant boundary and retention/security settings |
| Membership | User, organization, role, status, and audit timestamps |
| Project | Organization-scoped QAMesh project and report settings |
| Service credential | Hashed, expiring, revocable CI credential scoped to one organization and project |
| Run and event | Organization and project ownership plus the existing QAMesh run/event fields |
| Artifact | Organization/project/run ownership, object key, digest, media type, size, and retention |

Initial roles should be small and understandable: **owner** manages membership and organization
settings; **maintainer** manages projects and can ingest runs; **viewer** can read reports and
artifacts. Derive organization scope from the authenticated membership. Never trust a client-sent
`organization_id` as proof of access.

Browser sessions should use secure, HTTP-only, same-site cookies. Protect browser write routes from
CSRF. CI credentials should be project-scoped, shown once, stored only as hashes, independently
revocable, and accepted only over TLS. Rate-limit credential failures and upload requests.

## Storage and Tenant Isolation

Use PostgreSQL for shared run history and object storage for binary evidence. A hosted store instance
must be bound to a verified organization/project context for the full request. Keep tenant scope
outside user-controlled `RunRecord.metadata`.

Every tenant-owned relational row should carry an `organization_id`; project-owned rows should also
carry a `project_id`. Add composite foreign keys and uniqueness constraints that include tenant
scope. Enforce scoping in repository queries and PostgreSQL row-level security. Apply the tenant ID
inside each transaction with a transaction-local database setting, then test both the query layer
and the database policy. Use the existing `RunStore` protocol behind a tenant-bound store adapter;
do not change `EventSchemaV1` or make core imports depend on PostgreSQL.

Keep artifacts private. Store opaque object keys, verify the event/evidence ownership before every
download, and issue short-lived signed URLs only after authorization. Apply upload size limits,
content-type checks, digest verification, per-organization retention, and deletion workflows. Do not
serve an object merely because a client supplied an `EvidenceRef.path`.

## CI Ingestion Contract

Add a later `qamesh cloud push` command that uploads a completed local run, normalized events, and
selected evidence. Local run execution remains successful even when cloud sync is unavailable; the
push command reports its own result and never silently deletes local history.

The server should validate `schema_version`, event/run relationships, allowed sizes, and project
membership. Make retries idempotent using `(organization_id, project_id, run_id)` and
`(organization_id, event_id)`. Reject conflicting replays whose content differs; return an explicit
conflict rather than replacing history. Uploads should support a manifest of evidence digests and
provide a final acknowledgement with accepted counts and omitted-artifact reasons.

Support a metadata-only upload mode for teams that do not want screenshots, traces, or network
captures in hosted storage. Evidence upload should be separately selectable so CI users understand
what leaves their runner. Reports should preserve QAMesh's existing redaction disclosures.

## Delivery Sequence

1. **Threat model and contracts:** define tenant-owned records, API schema, retention, token
   lifecycle, and deletion semantics. Write cross-tenant abuse cases before implementing endpoints.
2. **Service foundation:** add the separately packaged service, PostgreSQL migrations, OIDC login,
   organization/project membership, audit records, and a protected health/readiness surface.
3. **Tenant-bound storage:** implement the PostgreSQL `RunStore` adapter and row-level policies;
   verify every read/write query runs with tenant context.
4. **Run ingestion:** add project-scoped CI credentials and idempotent upload of runs/events, with
   size limits and conflict responses.
5. **Artifact vault:** add private object storage, digest verification, retention, authorization,
   and short-lived downloads. Keep artifact upload optional.
6. **Team reporting:** adapt the current dashboard UI to hosted APIs, add project/team navigation,
   access-aware history and comparisons, and an audit view for membership and data changes.
7. **CLI sync and deployment:** ship `qamesh cloud push`, deployment templates, backup/restore
   instructions, monitoring, and incident procedures after the isolated service passes its security
   gates.

## Implementation Status

Keep the hosted release gated until the implemented HTTP and PostgreSQL contracts pass integration
coverage under a production-like database role.

| Delivery item | Status | Remaining work |
| :--- | :--- | :--- |
| Threat model and contracts | In progress | Complete retention, deletion, export, and operational contracts; test upload limits at service boundaries |
| Service foundation | Implemented, partially verified | HTTP contracts have fake-provider tests; CI provisions PostgreSQL for repository tests; complete live-provider and deployment verification |
| Tenant-bound storage | Implemented, CI verification configured | CI exercises forced RLS as a separate non-bypass login; inspect the CI result before hosted beta |
| Run ingestion | Implemented, CI verification configured | CI covers bounded validation, hash-only credentials, expiry, idempotent and concurrent replay, conflict, audit, and tenant scope |
| Artifact vault | Pending | Add private object storage, digest and size checks, authorization, retention, and deletion |
| Team reporting | Pending | Add hosted API adapter, team/project navigation, permission-aware history and comparisons, and audit views |
| CLI sync and deployment | In progress | `qamesh cloud push` is implemented; complete deployment, backup/restore, export, monitoring, and incident procedures |

The HTTP service tests use a fake OIDC provider and repository. They prove route behavior and cookie,
CSRF, membership, and audit contracts. The PostgreSQL integration test runs in its dedicated CI job
against a real database service, though that job has not been observed in this local session. Live
provider exchange and hosted artifact privacy still need end-to-end verification. Binary artifact
storage is not included in this service slice.

## Release Gates

The hosted beta is not ready until it passes these conditions:

- Cross-organization reads, writes, run IDs, event IDs, evidence IDs, and object keys are denied or
  returned as not found without revealing another tenant's data.
- Database row-level security is active in the production database role; tests prove queries fail
  closed when tenant context is absent or invalid.
- Role checks cover organization settings, project configuration, run upload, report viewing, and
  artifact downloads.
- Upload retries are idempotent; conflicting payloads are rejected; interrupted uploads do not
  produce visible partial runs.
- Credential rotation/revocation, membership removal, retention deletion, organization export, and
  backup restoration are exercised end to end.
- Artifact authorization and time-limited URL expiry are tested. Evidence remains private at the
  object-store ACL layer.
- Security logs identify the actor and tenant without recording bearer credentials or raw evidence.
- The local CLI, SQLite mode, and static report exports continue to work with the hosted service
  unavailable.

## Explicit Non-Goals for the First Hosted Release

Do not add managed test execution, billing, multi-region replication, public report links, arbitrary
plugin execution in the service, organization-wide secret storage, or AI analysis of uploaded
evidence. These capabilities need separate threat models and operational plans.

The existing local workflow remains the recommended path for individual projects. Teams should
adopt hosted storage when they need shared access controls and centralized history, not merely to
replace artifact hosting. The existing guidance to consider a PostgreSQL store when local history
outgrows SQLite remains useful for teams with concurrency or volume needs.

## Threat Model and Abuse Cases

Treat organization and project identifiers from requests, run metadata, and evidence references as
untrusted selectors. The service must build authorization scope from a verified identity or a
project-scoped credential, then apply the same scope at the API, repository, and database layers.
The current tenant policy implements role and request-scope checks only; the controls below remain
release requirements until the corresponding service and database integration tests exist.

| Abuse case | Required control | Verification before hosted beta |
| :--- | :--- | :--- |
| A caller changes `organization_id` or reuses another tenant's run, event, project, or artifact ID | Derive tenant scope from verified membership or credential; scope every lookup and enforce tenant-owned foreign keys | Cross-tenant API tests return not found or denied and disclose no record fields |
| A project-scoped credential reaches a sibling project or organization settings | Bind credential scope server-side and reject organization-wide permissions for project-bound contexts | Test every project route with a credential from a different project and organization |
| A query runs without tenant context or the database runtime role bypasses row policies | Enable and force row-level security; use a runtime role without owner, superuser, or `BYPASSRLS` privileges; set tenant context transaction-locally | PostgreSQL integration tests cover missing, malformed, and switched tenant context under the production role |
| A client supplies an evidence path or object key to read another team's artifact | Resolve evidence through an authorized database record; keep objects private and issue short-lived links only after authorization | Test guessed IDs, altered keys, expired links, and revoked membership against a private object store |
| CI retries a run upload or changes the content under an existing run ID | Use tenant-scoped idempotency keys, transactions, and explicit conflict responses | Repeat identical uploads and conflicting uploads; verify no partial run becomes visible |
| A token, trace, screenshot, or network capture appears in application logs | Hash stored credentials; redact authorization headers and sensitive evidence; log actor and tenant IDs only | Automated log-capture tests and a review of error paths and observability exporters |
| A browser session is used cross-site to change team data | Use secure same-site cookies and CSRF protection on browser write routes | Browser integration tests reject cross-site writes and accept valid same-origin requests |

Until those checks run against the actual API, PostgreSQL role, and object store, the in-process
`TenantContext` is a policy building block and does not establish production tenant isolation.
