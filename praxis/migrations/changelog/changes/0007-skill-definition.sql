--liquibase formatted sql

--changeset praxis:0007-skill-definition
-- A declarative procedure submitted through POST /skills has no file
-- behind it, so its SKILL.md lives on the row. Approval re-compiles from
-- this, binding the published capability to the exact reviewed document.
ALTER TABLE skills ADD COLUMN IF NOT EXISTS definition text NOT NULL DEFAULT '';

--rollback ALTER TABLE skills DROP COLUMN IF EXISTS definition;
