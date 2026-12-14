--liquibase formatted sql

--changeset praxis:0005-a-plan-and-langgraph
-- tasks.plan is durable task data (not execution state), so it lives on
-- the task and not in the checkpoint: resuming in a fresh process needs
-- the plan to rebuild the graph, and the checkpoint supplies how far it got.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS plan json NOT NULL DEFAULT '[]';

CREATE TABLE IF NOT EXISTS langgraph_checkpoints (
    seq serial PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    thread_id varchar(128) NOT NULL,
    checkpoint_ns varchar(256) NOT NULL DEFAULT '',
    checkpoint_id varchar(128) NOT NULL,
    parent_checkpoint_id varchar(128),
    checkpoint bytea NOT NULL,
    checkpoint_type varchar(64) NOT NULL DEFAULT 'json',
    checkpoint_metadata bytea NOT NULL,
    metadata_type varchar(64) NOT NULL DEFAULT 'json',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_langgraph_checkpoints_thread ON langgraph_checkpoints (thread_id);
CREATE INDEX IF NOT EXISTS ix_langgraph_checkpoints_cid ON langgraph_checkpoints (checkpoint_id);
CREATE INDEX IF NOT EXISTS ix_langgraph_checkpoints_tenant ON langgraph_checkpoints (tenant_id);

CREATE TABLE IF NOT EXISTS langgraph_writes (
    seq serial PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    thread_id varchar(128) NOT NULL,
    checkpoint_ns varchar(256) NOT NULL DEFAULT '',
    checkpoint_id varchar(128) NOT NULL,
    task_id varchar(128) NOT NULL,
    task_path varchar(256) NOT NULL DEFAULT '',
    idx integer NOT NULL DEFAULT 0,
    channel varchar(256) NOT NULL,
    value bytea NOT NULL,
    value_type varchar(64) NOT NULL DEFAULT 'json',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_langgraph_writes_thread ON langgraph_writes (thread_id);
CREATE INDEX IF NOT EXISTS ix_langgraph_writes_cid ON langgraph_writes (checkpoint_id);
CREATE INDEX IF NOT EXISTS ix_langgraph_writes_tenant ON langgraph_writes (tenant_id);

-- The LangGraph tables REPLACE task_checkpoints from 0004.
DROP TABLE IF EXISTS task_checkpoints;

--rollback DROP TABLE IF EXISTS langgraph_writes;
--rollback DROP TABLE IF EXISTS langgraph_checkpoints;
--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS plan;

--changeset praxis:0005-b-memory
CREATE TABLE IF NOT EXISTS memory_entries (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    user_id varchar(36),
    workspace_id varchar(128),
    agent_name varchar(128),
    kind varchar(32) NOT NULL,
    key varchar(512) NOT NULL,
    value json NOT NULL DEFAULT '{}',
    source varchar(32) NOT NULL DEFAULT 'agent_inferred',
    confidence double precision NOT NULL DEFAULT '1.0',
    detail json NOT NULL DEFAULT '{}',
    superseded_by varchar(36),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_memory_entries_tenant_id ON memory_entries (tenant_id);
CREATE INDEX IF NOT EXISTS ix_memory_entries_user_id ON memory_entries (user_id);
CREATE INDEX IF NOT EXISTS ix_memory_entries_workspace_id ON memory_entries (workspace_id);
CREATE INDEX IF NOT EXISTS ix_memory_entries_agent_name ON memory_entries (agent_name);
CREATE INDEX IF NOT EXISTS ix_memory_entries_kind ON memory_entries (kind);
CREATE INDEX IF NOT EXISTS ix_memory_entries_key ON memory_entries (key);
CREATE INDEX IF NOT EXISTS ix_memory_entries_expires_at ON memory_entries (expires_at);
CREATE INDEX IF NOT EXISTS ix_memory_entries_created_at ON memory_entries (created_at);

--rollback DROP TABLE IF EXISTS memory_entries;

--changeset praxis:0005-c-schedules
CREATE TABLE IF NOT EXISTS schedules (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    name varchar(256) NOT NULL,
    intent_text text NOT NULL,
    principal_user_id varchar(36),
    interval_seconds integer,
    cron varchar(128),
    timezone_name varchar(64) NOT NULL DEFAULT 'UTC',
    state varchar(32) NOT NULL DEFAULT 'active',
    overlap_policy varchar(32) NOT NULL DEFAULT 'skip',
    missed_run_policy varchar(32) NOT NULL DEFAULT 'run_once',
    connector_name varchar(256),
    last_run_at timestamptz,
    next_run_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_schedules_tenant_id ON schedules (tenant_id);
CREATE INDEX IF NOT EXISTS ix_schedules_state ON schedules (state);
CREATE INDEX IF NOT EXISTS ix_schedules_next_run_at ON schedules (next_run_at);

-- The unique idempotency_key IS the multi-worker claim: two workers racing
-- for the same slot both insert, and exactly one wins.
CREATE TABLE IF NOT EXISTS schedule_runs (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    schedule_id varchar(36) NOT NULL,
    idempotency_key varchar(64) NOT NULL,
    scheduled_for timestamptz NOT NULL,
    started_at timestamptz,
    finished_at timestamptz,
    task_id varchar(36),
    status varchar(32) NOT NULL DEFAULT 'pending',
    detail text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT schedule_runs_idempotency_key_key UNIQUE (idempotency_key)
);
CREATE INDEX IF NOT EXISTS ix_schedule_runs_tenant_id ON schedule_runs (tenant_id);
CREATE INDEX IF NOT EXISTS ix_schedule_runs_schedule_id ON schedule_runs (schedule_id);
CREATE INDEX IF NOT EXISTS ix_schedule_runs_idempotency ON schedule_runs (idempotency_key);

--rollback DROP TABLE IF EXISTS schedule_runs;
--rollback DROP TABLE IF EXISTS schedules;

--changeset praxis:0005-d-dead-letter-and-dashboards
CREATE TABLE IF NOT EXISTS dead_letter (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    job_type varchar(128) NOT NULL,
    job_key varchar(256) NOT NULL,
    payload json NOT NULL DEFAULT '{}',
    attempts integer NOT NULL DEFAULT 0,
    failures json NOT NULL DEFAULT '[]',
    state varchar(32) NOT NULL DEFAULT 'pending_retry',
    next_retry_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_dead_letter_tenant_id ON dead_letter (tenant_id);
CREATE INDEX IF NOT EXISTS ix_dead_letter_job_type ON dead_letter (job_type);
CREATE INDEX IF NOT EXISTS ix_dead_letter_job_key ON dead_letter (job_key);
CREATE INDEX IF NOT EXISTS ix_dead_letter_state ON dead_letter (state);
CREATE INDEX IF NOT EXISTS ix_dead_letter_next_retry ON dead_letter (next_retry_at);

CREATE TABLE IF NOT EXISTS dashboards (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    title varchar(512) NOT NULL,
    description text NOT NULL DEFAULT '',
    owner_user_id varchar(36),
    spec_version integer NOT NULL DEFAULT 1,
    spec json NOT NULL DEFAULT '{}',
    refresh_interval_seconds integer,
    last_refreshed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_dashboards_tenant_id ON dashboards (tenant_id);

--rollback DROP TABLE IF EXISTS dashboards;
--rollback DROP TABLE IF EXISTS dead_letter;
