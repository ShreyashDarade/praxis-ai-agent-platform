--liquibase formatted sql

-- Identity / isolation substrate: tenants, users, api_keys, audit_log,
-- approval_records, a tenant_id on every tenant-owned table, and the
-- versioned skill manifest. The default tenant is inserted BEFORE the
-- tenant_id columns are added so every pre-existing row backfills into a
-- real tenant (via the column default) rather than a dangling id.

--changeset praxis:0003-a-identity-tables
CREATE TABLE IF NOT EXISTS tenants (
    id varchar(36) PRIMARY KEY,
    slug varchar(128) NOT NULL,
    name varchar(256) NOT NULL,
    active boolean NOT NULL DEFAULT true,
    settings json NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT tenants_slug_key UNIQUE (slug)
);

INSERT INTO tenants (id, slug, name, active, settings, created_at)
VALUES ('00000000-0000-0000-0000-000000000001', 'default', 'Default Tenant', true, '{}', now())
ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS users (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL,
    email varchar(320) NOT NULL,
    display_name varchar(256) NOT NULL DEFAULT '',
    roles json NOT NULL DEFAULT '[]',
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_users_tenant_id ON users (tenant_id);
CREATE INDEX IF NOT EXISTS ix_users_email ON users (email);

CREATE TABLE IF NOT EXISTS api_keys (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL,
    user_id varchar(36) NOT NULL,
    name varchar(256) NOT NULL DEFAULT '',
    key_hash varchar(64) NOT NULL,
    scopes json,
    expires_at timestamptz,
    revoked_at timestamptz,
    last_used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_api_keys_tenant_id ON api_keys (tenant_id);
CREATE INDEX IF NOT EXISTS ix_api_keys_user_id ON api_keys (user_id);
CREATE UNIQUE INDEX IF NOT EXISTS ix_api_keys_key_hash ON api_keys (key_hash);

CREATE TABLE IF NOT EXISTS audit_log (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL,
    actor_user_id varchar(36),
    action varchar(128) NOT NULL,
    resource_type varchar(64) NOT NULL DEFAULT '',
    resource_id varchar(256),
    decision varchar(32) NOT NULL DEFAULT 'allowed',
    reason text NOT NULL DEFAULT '',
    detail json NOT NULL DEFAULT '{}',
    correlation_id varchar(36),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_audit_log_tenant_id ON audit_log (tenant_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_actor_user_id ON audit_log (actor_user_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_action ON audit_log (action);
CREATE INDEX IF NOT EXISTS ix_audit_log_resource_id ON audit_log (resource_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_correlation_id ON audit_log (correlation_id);
CREATE INDEX IF NOT EXISTS ix_audit_log_created_at ON audit_log (created_at);

CREATE TABLE IF NOT EXISTS approval_records (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL,
    task_id varchar(36) NOT NULL,
    step_index integer NOT NULL DEFAULT 0,
    action varchar(256) NOT NULL DEFAULT '',
    action_hash varchar(64) NOT NULL,
    idempotency_key varchar(128) NOT NULL,
    approver_user_id varchar(36),
    approved boolean,
    expires_at timestamptz NOT NULL,
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_approval_records_tenant_id ON approval_records (tenant_id);
CREATE INDEX IF NOT EXISTS ix_approval_records_task_id ON approval_records (task_id);
CREATE INDEX IF NOT EXISTS ix_approval_records_action_hash ON approval_records (action_hash);
CREATE UNIQUE INDEX IF NOT EXISTS ix_approval_records_idempotency_key
    ON approval_records (idempotency_key);

--rollback DROP TABLE IF EXISTS approval_records;
--rollback DROP TABLE IF EXISTS audit_log;
--rollback DROP TABLE IF EXISTS api_keys;
--rollback DROP TABLE IF EXISTS users;
--rollback DROP TABLE IF EXISTS tenants;

--changeset praxis:0003-b-tenant-scoping
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001';
ALTER TABLE attachments ADD COLUMN IF NOT EXISTS tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001';
ALTER TABLE skills ADD COLUMN IF NOT EXISTS tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001';
ALTER TABLE vector_chunks ADD COLUMN IF NOT EXISTS tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001';
ALTER TABLE graph_edges ADD COLUMN IF NOT EXISTS tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001';

CREATE INDEX IF NOT EXISTS ix_tasks_tenant_id ON tasks (tenant_id);
CREATE INDEX IF NOT EXISTS ix_attachments_tenant_id ON attachments (tenant_id);
CREATE INDEX IF NOT EXISTS ix_skills_tenant_id ON skills (tenant_id);
CREATE INDEX IF NOT EXISTS ix_vector_chunks_tenant_id ON vector_chunks (tenant_id);
CREATE INDEX IF NOT EXISTS ix_graph_edges_tenant_id ON graph_edges (tenant_id);

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS created_by_user_id varchar(36);
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS mode varchar(16) NOT NULL DEFAULT 'execute';
ALTER TABLE attachments ADD COLUMN IF NOT EXISTS uploaded_by_user_id varchar(36);

CREATE INDEX IF NOT EXISTS ix_vector_chunks_tenant_doc ON vector_chunks (tenant_id, doc_id);
CREATE INDEX IF NOT EXISTS ix_graph_edges_tenant_source ON graph_edges (tenant_id, source);

--rollback DROP INDEX IF EXISTS ix_graph_edges_tenant_source;
--rollback DROP INDEX IF EXISTS ix_vector_chunks_tenant_doc;
--rollback ALTER TABLE attachments DROP COLUMN IF EXISTS uploaded_by_user_id;
--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS mode;
--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS created_by_user_id;
--rollback ALTER TABLE graph_edges DROP COLUMN IF EXISTS tenant_id;
--rollback ALTER TABLE vector_chunks DROP COLUMN IF EXISTS tenant_id;
--rollback ALTER TABLE skills DROP COLUMN IF EXISTS tenant_id;
--rollback ALTER TABLE attachments DROP COLUMN IF EXISTS tenant_id;
--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS tenant_id;

--changeset praxis:0003-c-skill-manifest
ALTER TABLE skills
    ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS status varchar(32) NOT NULL DEFAULT 'active',
    ADD COLUMN IF NOT EXISTS owner varchar(256) NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS description text NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS required_permissions json NOT NULL DEFAULT '[]',
    ADD COLUMN IF NOT EXISTS supported_connectors json NOT NULL DEFAULT '[]',
    ADD COLUMN IF NOT EXISTS dependencies json NOT NULL DEFAULT '[]',
    ADD COLUMN IF NOT EXISTS model_requirements json NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS execution_budget json NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS test_cases json NOT NULL DEFAULT '[]',
    ADD COLUMN IF NOT EXISTS code_hash varchar(64) NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS source_path varchar(512) NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS approved_by_user_id varchar(36),
    ADD COLUMN IF NOT EXISTS approved_at timestamptz,
    ADD COLUMN IF NOT EXISTS health_status varchar(32) NOT NULL DEFAULT 'unknown';

--rollback ALTER TABLE skills DROP COLUMN IF EXISTS health_status, DROP COLUMN IF EXISTS approved_at, DROP COLUMN IF EXISTS approved_by_user_id, DROP COLUMN IF EXISTS source_path, DROP COLUMN IF EXISTS code_hash, DROP COLUMN IF EXISTS test_cases, DROP COLUMN IF EXISTS execution_budget, DROP COLUMN IF EXISTS model_requirements, DROP COLUMN IF EXISTS dependencies, DROP COLUMN IF EXISTS supported_connectors, DROP COLUMN IF EXISTS required_permissions, DROP COLUMN IF EXISTS description, DROP COLUMN IF EXISTS owner, DROP COLUMN IF EXISTS status, DROP COLUMN IF EXISTS version;

--changeset praxis:0003-d-skill-versioned-uniqueness
-- A versioned catalogue keeps every published version and two tenants may
-- own same-named skills, so the global UNIQUE(name) is replaced by
-- UNIQUE(tenant_id, name, version).
ALTER TABLE skills DROP CONSTRAINT IF EXISTS skills_name_key;
CREATE INDEX IF NOT EXISTS ix_skills_name ON skills (name);
CREATE INDEX IF NOT EXISTS ix_skills_status ON skills (status);

--rollback ALTER TABLE skills DROP CONSTRAINT IF EXISTS uq_skills_tenant_name_version;
--rollback DROP INDEX IF EXISTS ix_skills_status;
--rollback DROP INDEX IF EXISTS ix_skills_name;
--rollback ALTER TABLE skills ADD CONSTRAINT skills_name_key UNIQUE (name);

--changeset praxis:0003-e-skill-unique-constraint splitStatements:false
-- ADD CONSTRAINT has no IF NOT EXISTS, so guard it in a DO block (which
-- also needs splitStatements:false so its inner semicolons are not split).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_skills_tenant_name_version'
          AND conrelid = 'skills'::regclass
    ) THEN
        ALTER TABLE skills
            ADD CONSTRAINT uq_skills_tenant_name_version UNIQUE (tenant_id, name, version);
    END IF;
END
$$;

--rollback ALTER TABLE skills DROP CONSTRAINT IF EXISTS uq_skills_tenant_name_version;
