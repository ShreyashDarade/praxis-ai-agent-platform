--liquibase formatted sql

--changeset praxis:0008-task-ledger
-- The harness's evidence ledger: every attempt, each step as a claim with
-- a verdict, the justification for each retry, and any blocker. Durable
-- task history, kept on the row (checkpoints carry execution state and
-- are pruned; this is not).
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS ledger json;

--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS ledger;
