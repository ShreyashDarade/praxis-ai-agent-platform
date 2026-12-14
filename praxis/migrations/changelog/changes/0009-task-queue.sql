--liquibase formatted sql

--changeset praxis:0009-task-queue
-- Durable work queue for task execution (see ARCHITECTURE.md section 7).
-- One row per queued task. Workers claim with SELECT ... FOR UPDATE SKIP
-- LOCKED and hold a lease they must heartbeat; a reaper requeues rows whose
-- lease expired because the worker died. `principal` is the submitter's
-- identity, so the worker runs the task with the submitter's permissions
-- and not with a broader system identity.
CREATE TABLE IF NOT EXISTS task_queue (
    task_id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
    state varchar(16) NOT NULL DEFAULT 'queued',
    attempts integer NOT NULL DEFAULT 0,
    max_attempts integer NOT NULL DEFAULT 3,
    available_at timestamptz NOT NULL DEFAULT now(),
    lease_owner varchar(128),
    lease_expires_at timestamptz,
    principal json NOT NULL DEFAULT '{}',
    last_error text NOT NULL DEFAULT '',
    enqueued_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS ix_task_queue_claim ON task_queue (state, available_at);
CREATE INDEX IF NOT EXISTS ix_task_queue_lease_expires_at ON task_queue (lease_expires_at);
CREATE INDEX IF NOT EXISTS ix_task_queue_tenant_id ON task_queue (tenant_id);

--rollback DROP TABLE IF EXISTS task_queue;
