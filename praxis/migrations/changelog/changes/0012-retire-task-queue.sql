--liquibase formatted sql

--changeset praxis:0012-retire-task-queue
--preconditions onFail:MARK_RAN
--precondition-sql-check expectedResult:1 SELECT count(*) FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = 'task_queue'
--comment: Move unfinished work from the old task_queue table into PgQueuer, then drop it.
-- Rows still `queued` or `running` become PgQueuer jobs with the same
-- payload the worker reads ({"task_id", "principal"}), deduplicated by
-- task id. A `running` row's worker belongs to the old queue and is gone
-- after the upgrade, so it is re-queued; the worker skips any task that
-- already finished (see praxis.orchestration.worker). `done`/`failed`
-- rows are history only and are not carried over.
INSERT INTO pgqueuer (priority, status, entrypoint, dedupe_key, payload, execute_after, attempts)
SELECT 0,
       'queued'::pgqueuer_status,
       'praxis.task',
       q.task_id,
       convert_to(json_build_object('task_id', q.task_id, 'principal', q.principal)::text, 'UTF8'),
       GREATEST(q.available_at, now()),
       q.attempts
FROM task_queue q
WHERE q.state IN ('queued', 'running')
ON CONFLICT DO NOTHING;
DROP TABLE task_queue;
--rollback CREATE TABLE IF NOT EXISTS task_queue (task_id varchar(36) PRIMARY KEY, tenant_id varchar(36) NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001', state varchar(16) NOT NULL DEFAULT 'queued', attempts integer NOT NULL DEFAULT 0, max_attempts integer NOT NULL DEFAULT 3, available_at timestamptz NOT NULL DEFAULT now(), lease_owner varchar(128), lease_expires_at timestamptz, principal json NOT NULL DEFAULT '{}', last_error text NOT NULL DEFAULT '', enqueued_at timestamptz NOT NULL DEFAULT now(), started_at timestamptz, finished_at timestamptz);
