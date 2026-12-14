--liquibase formatted sql

--changeset praxis:0002-task-execution-fields
-- The three columns the Orchestrator needs on `tasks`: the materialized
-- plan's checklist, what a paused task is waiting on, and the final
-- result. `status` keeps its type; only its value set grows.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS checklist json NOT NULL DEFAULT '[]';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS pending_input json;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS result json;

--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS result;
--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS pending_input;
--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS checklist;
