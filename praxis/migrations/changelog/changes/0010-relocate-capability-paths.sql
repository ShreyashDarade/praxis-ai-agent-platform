--liquibase formatted sql

--changeset praxis:0010-relocate-capability-paths
-- The restructuring (MIGRATION_PLAN.md) moved synthesized skills from
-- praxis/agents/skills/ to praxis/skills/ and the quarantine folder from
-- praxis/agents/_quarantine/ to praxis/_quarantine/. skills.source_path stores
-- absolute paths, so existing rows must follow or quarantined code could never
-- be promoted. Both path separators are handled (Linux and Windows hosts).
UPDATE skills SET source_path = replace(source_path, '/praxis/agents/skills/', '/praxis/skills/')
WHERE source_path LIKE '%/praxis/agents/skills/%';
UPDATE skills SET source_path = replace(source_path, '\praxis\agents\skills\', '\praxis\skills\')
WHERE source_path LIKE '%\\praxis\\agents\\skills\\%';
UPDATE skills SET source_path = replace(source_path, '/praxis/agents/_quarantine/', '/praxis/_quarantine/')
WHERE source_path LIKE '%/praxis/agents/_quarantine/%';
UPDATE skills SET source_path = replace(source_path, '\praxis\agents\_quarantine\', '\praxis\_quarantine\')
WHERE source_path LIKE '%\\praxis\\agents\\\_quarantine\\%';

--rollback UPDATE skills SET source_path = replace(source_path, '/praxis/skills/', '/praxis/agents/skills/') WHERE source_path LIKE '%/praxis/skills/%';
--rollback UPDATE skills SET source_path = replace(source_path, '\praxis\skills\', '\praxis\agents\skills\') WHERE source_path LIKE '%\\praxis\\skills\\%';
--rollback UPDATE skills SET source_path = replace(source_path, '/praxis/_quarantine/', '/praxis/agents/_quarantine/') WHERE source_path LIKE '%/praxis/\_quarantine/%';
--rollback UPDATE skills SET source_path = replace(source_path, '\praxis\_quarantine\', '\praxis\agents\_quarantine\') WHERE source_path LIKE '%\\praxis\\\_quarantine\\%';
