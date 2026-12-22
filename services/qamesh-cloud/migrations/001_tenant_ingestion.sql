-- Apply with a database migration administrator. The application must be granted membership in
-- qamesh_runtime and must not connect as a superuser or a BYPASSRLS role.
DO $$
BEGIN
    CREATE ROLE qamesh_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
EXCEPTION WHEN duplicate_object THEN
    ALTER ROLE qamesh_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
END $$;

CREATE TABLE IF NOT EXISTS qamesh_schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS qamesh_organizations (
    organization_id UUID PRIMARY KEY,
    display_name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS qamesh_projects (
    organization_id UUID NOT NULL REFERENCES qamesh_organizations(organization_id),
    project_id UUID NOT NULL,
    display_name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (organization_id, project_id)
);

CREATE TABLE IF NOT EXISTS qamesh_memberships (
    organization_id UUID NOT NULL REFERENCES qamesh_organizations(organization_id),
    project_id UUID,
    subject_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'maintainer', 'viewer')),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (length(subject_id) BETWEEN 1 AND 512),
    FOREIGN KEY (organization_id, project_id)
        REFERENCES qamesh_projects(organization_id, project_id),
    UNIQUE (organization_id, project_id, subject_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS qamesh_memberships_org_subject_idx
    ON qamesh_memberships(organization_id, subject_id) WHERE project_id IS NULL;

CREATE INDEX IF NOT EXISTS qamesh_memberships_subject_idx
    ON qamesh_memberships(subject_id, active);

CREATE TABLE IF NOT EXISTS qamesh_audit_events (
    audit_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    action TEXT NOT NULL,
    actor_subject TEXT,
    organization_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    occurred_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS qamesh_project_credentials (
    credential_id UUID PRIMARY KEY,
    organization_id UUID NOT NULL,
    project_id UUID NOT NULL,
    token_sha256 CHAR(64) NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (organization_id, project_id)
        REFERENCES qamesh_projects(organization_id, project_id)
);

CREATE TABLE IF NOT EXISTS qamesh_runs (
    organization_id UUID NOT NULL,
    project_id UUID NOT NULL,
    run_id TEXT NOT NULL,
    payload_sha256 CHAR(64) NOT NULL,
    run_payload JSONB NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (organization_id, project_id, run_id),
    FOREIGN KEY (organization_id, project_id)
        REFERENCES qamesh_projects(organization_id, project_id)
);

CREATE INDEX IF NOT EXISTS qamesh_runs_recent_idx
    ON qamesh_runs(organization_id, project_id, received_at DESC);

CREATE TABLE IF NOT EXISTS qamesh_events (
    organization_id UUID NOT NULL,
    project_id UUID NOT NULL,
    run_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_payload JSONB NOT NULL,
    PRIMARY KEY (organization_id, project_id, run_id, event_id),
    FOREIGN KEY (organization_id, project_id, run_id)
        REFERENCES qamesh_runs(organization_id, project_id, run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS qamesh_events_run_idx
    ON qamesh_events(organization_id, project_id, run_id);
CREATE INDEX IF NOT EXISTS qamesh_events_status_idx
    ON qamesh_events((event_payload ->> 'status'));

ALTER TABLE qamesh_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE qamesh_memberships FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS qamesh_memberships_subject ON qamesh_memberships;
CREATE POLICY qamesh_memberships_subject ON qamesh_memberships
    FOR SELECT TO qamesh_runtime
    USING (subject_id = current_setting('qamesh.subject', true));

ALTER TABLE qamesh_audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE qamesh_audit_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS qamesh_audit_subject ON qamesh_audit_events;
CREATE POLICY qamesh_audit_subject ON qamesh_audit_events
    FOR INSERT TO qamesh_runtime
    WITH CHECK (
        actor_subject IS NULL
        OR actor_subject = current_setting('qamesh.subject', true)
    );

ALTER TABLE qamesh_project_credentials ENABLE ROW LEVEL SECURITY;
ALTER TABLE qamesh_project_credentials FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS qamesh_credentials_token_lookup ON qamesh_project_credentials;
CREATE POLICY qamesh_credentials_token_lookup ON qamesh_project_credentials
    FOR SELECT TO qamesh_runtime
    USING (
        (
            token_sha256 = current_setting('qamesh.credential_hash', true)
            OR credential_id = current_setting('qamesh.credential_id', true)::uuid
            OR EXISTS (
                SELECT 1 FROM qamesh_memberships membership
                WHERE membership.organization_id = qamesh_project_credentials.organization_id
                  AND (
                      membership.project_id IS NULL
                      OR membership.project_id = qamesh_project_credentials.project_id
                  )
                  AND membership.subject_id = current_setting('qamesh.subject', true)
                  AND membership.active = TRUE
                  AND membership.role IN ('owner', 'maintainer')
            )
        )
        AND revoked_at IS NULL
        AND (expires_at IS NULL OR expires_at > now())
    );
DROP POLICY IF EXISTS qamesh_credentials_insert ON qamesh_project_credentials;
CREATE POLICY qamesh_credentials_insert ON qamesh_project_credentials
    FOR INSERT TO qamesh_runtime
    WITH CHECK (
        organization_id = current_setting('qamesh.organization_id', true)::uuid
        AND project_id = current_setting('qamesh.project_id', true)::uuid
        AND EXISTS (
            SELECT 1 FROM qamesh_memberships membership
            WHERE membership.organization_id = qamesh_project_credentials.organization_id
              AND (membership.project_id IS NULL OR membership.project_id = qamesh_project_credentials.project_id)
              AND membership.subject_id = current_setting('qamesh.subject', true)
              AND membership.active = TRUE
              AND membership.role IN ('owner', 'maintainer')
        )
    );
DROP POLICY IF EXISTS qamesh_credentials_update ON qamesh_project_credentials;
CREATE POLICY qamesh_credentials_update ON qamesh_project_credentials
    FOR UPDATE TO qamesh_runtime
    USING (
        organization_id = current_setting('qamesh.organization_id', true)::uuid
        AND project_id = current_setting('qamesh.project_id', true)::uuid
        AND EXISTS (
            SELECT 1 FROM qamesh_memberships membership
            WHERE membership.organization_id = qamesh_project_credentials.organization_id
              AND (membership.project_id IS NULL OR membership.project_id = qamesh_project_credentials.project_id)
              AND membership.subject_id = current_setting('qamesh.subject', true)
              AND membership.active = TRUE
              AND membership.role IN ('owner', 'maintainer')
        )
    )
    WITH CHECK (
        organization_id = current_setting('qamesh.organization_id', true)::uuid
        AND project_id = current_setting('qamesh.project_id', true)::uuid
    );

ALTER TABLE qamesh_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE qamesh_runs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS qamesh_runs_read ON qamesh_runs;
CREATE POLICY qamesh_runs_read ON qamesh_runs
    FOR SELECT TO qamesh_runtime
    USING (
        organization_id = current_setting('qamesh.organization_id', true)::uuid
        AND project_id = current_setting('qamesh.project_id', true)::uuid
        AND EXISTS (
            SELECT 1 FROM qamesh_memberships membership
            WHERE membership.organization_id = qamesh_runs.organization_id
              AND (membership.project_id IS NULL OR membership.project_id = qamesh_runs.project_id)
              AND membership.subject_id = current_setting('qamesh.subject', true)
              AND membership.active = TRUE
        )
        OR (
            organization_id = current_setting('qamesh.organization_id', true)::uuid
            AND project_id = current_setting('qamesh.project_id', true)::uuid
            AND EXISTS (
                SELECT 1 FROM qamesh_project_credentials credential
                WHERE credential.credential_id =
                    current_setting('qamesh.credential_id', true)::uuid
                  AND credential.organization_id = qamesh_runs.organization_id
                  AND credential.project_id = qamesh_runs.project_id
                  AND credential.revoked_at IS NULL
                  AND (credential.expires_at IS NULL OR credential.expires_at > now())
            )
        )
    );
DROP POLICY IF EXISTS qamesh_runs_insert ON qamesh_runs;
CREATE POLICY qamesh_runs_insert ON qamesh_runs
    FOR INSERT TO qamesh_runtime
    WITH CHECK (
        organization_id = current_setting('qamesh.organization_id', true)::uuid
        AND project_id = current_setting('qamesh.project_id', true)::uuid
        AND (
            EXISTS (
                SELECT 1 FROM qamesh_memberships membership
                WHERE membership.organization_id = qamesh_runs.organization_id
                  AND (membership.project_id IS NULL OR membership.project_id = qamesh_runs.project_id)
                  AND membership.subject_id = current_setting('qamesh.subject', true)
                  AND membership.active = TRUE
                  AND membership.role IN ('owner', 'maintainer')
            )
            OR EXISTS (
                SELECT 1 FROM qamesh_project_credentials credential
                WHERE credential.credential_id =
                    current_setting('qamesh.credential_id', true)::uuid
                  AND credential.organization_id = qamesh_runs.organization_id
                  AND credential.project_id = qamesh_runs.project_id
                  AND credential.revoked_at IS NULL
                  AND (credential.expires_at IS NULL OR credential.expires_at > now())
            )
        )
    );

ALTER TABLE qamesh_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE qamesh_events FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS qamesh_events_read ON qamesh_events;
CREATE POLICY qamesh_events_read ON qamesh_events
    FOR SELECT TO qamesh_runtime
    USING (
        organization_id = current_setting('qamesh.organization_id', true)::uuid
        AND project_id = current_setting('qamesh.project_id', true)::uuid
        AND EXISTS (
            SELECT 1 FROM qamesh_memberships membership
            WHERE membership.organization_id = qamesh_events.organization_id
              AND (membership.project_id IS NULL OR membership.project_id = qamesh_events.project_id)
              AND membership.subject_id = current_setting('qamesh.subject', true)
              AND membership.active = TRUE
        )
        OR (
            organization_id = current_setting('qamesh.organization_id', true)::uuid
            AND project_id = current_setting('qamesh.project_id', true)::uuid
            AND EXISTS (
                SELECT 1 FROM qamesh_project_credentials credential
                WHERE credential.credential_id =
                    current_setting('qamesh.credential_id', true)::uuid
                  AND credential.organization_id = qamesh_events.organization_id
                  AND credential.project_id = qamesh_events.project_id
                  AND credential.revoked_at IS NULL
                  AND (credential.expires_at IS NULL OR credential.expires_at > now())
            )
        )
    );
DROP POLICY IF EXISTS qamesh_events_insert ON qamesh_events;
CREATE POLICY qamesh_events_insert ON qamesh_events
    FOR INSERT TO qamesh_runtime
    WITH CHECK (
        organization_id = current_setting('qamesh.organization_id', true)::uuid
        AND project_id = current_setting('qamesh.project_id', true)::uuid
        AND (
            EXISTS (
                SELECT 1 FROM qamesh_memberships membership
                WHERE membership.organization_id = qamesh_events.organization_id
                  AND (membership.project_id IS NULL OR membership.project_id = qamesh_events.project_id)
                  AND membership.subject_id = current_setting('qamesh.subject', true)
                  AND membership.active = TRUE
                  AND membership.role IN ('owner', 'maintainer')
            )
            OR EXISTS (
                SELECT 1 FROM qamesh_project_credentials credential
                WHERE credential.credential_id =
                    current_setting('qamesh.credential_id', true)::uuid
                  AND credential.organization_id = qamesh_events.organization_id
                  AND credential.project_id = qamesh_events.project_id
                  AND credential.revoked_at IS NULL
                  AND (credential.expires_at IS NULL OR credential.expires_at > now())
            )
        )
    );

GRANT SELECT ON qamesh_schema_migrations TO qamesh_runtime;
GRANT SELECT ON qamesh_memberships TO qamesh_runtime;
GRANT SELECT, INSERT, UPDATE ON qamesh_project_credentials TO qamesh_runtime;
GRANT INSERT ON qamesh_audit_events TO qamesh_runtime;
GRANT USAGE, SELECT ON SEQUENCE qamesh_audit_events_audit_id_seq TO qamesh_runtime;
GRANT SELECT, INSERT ON qamesh_runs, qamesh_events TO qamesh_runtime;

INSERT INTO qamesh_schema_migrations(version) VALUES (1)
ON CONFLICT (version) DO NOTHING;
