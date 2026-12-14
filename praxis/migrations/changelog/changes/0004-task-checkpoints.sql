--liquibase formatted sql

--changeset praxis:0004-task-checkpoints
-- Superseded by the LangGraph tables in 0005, which drops it. Kept so the
-- history is a faithful 1:1 of the Alembic revisions it replaces.
CREATE TABLE IF NOT EXISTS task_checkpoints (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    task_id varchar(36) NOT NULL,
    state json NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT task_checkpoints_task_id_key UNIQUE (task_id)
);
CREATE INDEX IF NOT EXISTS ix_task_checkpoints_task_id ON task_checkpoints (task_id);
CREATE INDEX IF NOT EXISTS ix_task_checkpoints_tenant_id ON task_checkpoints (tenant_id);

--rollback DROP TABLE IF EXISTS task_checkpoints;
