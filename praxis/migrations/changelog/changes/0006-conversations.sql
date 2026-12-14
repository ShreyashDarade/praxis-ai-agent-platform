--liquibase formatted sql

--changeset praxis:0006-conversations
CREATE TABLE IF NOT EXISTS conversations (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL,
    user_id varchar(36),
    title varchar(512) NOT NULL DEFAULT '',
    connector_name varchar(256),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conversations_tenant_id ON conversations (tenant_id);
CREATE INDEX IF NOT EXISTS ix_conversations_user_id ON conversations (user_id);

CREATE TABLE IF NOT EXISTS messages (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL,
    conversation_id varchar(36) NOT NULL,
    role varchar(16) NOT NULL,
    content text NOT NULL DEFAULT '',
    task_id varchar(36),
    attachment_ids json NOT NULL,
    evidence json NOT NULL,
    limitations json NOT NULL,
    created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_messages_tenant_id ON messages (tenant_id);
CREATE INDEX IF NOT EXISTS ix_messages_conversation_id ON messages (conversation_id);
CREATE INDEX IF NOT EXISTS ix_messages_task_id ON messages (task_id);
CREATE INDEX IF NOT EXISTS ix_messages_created_at ON messages (created_at);

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS conversation_id varchar(36);
CREATE INDEX IF NOT EXISTS ix_tasks_conversation_id ON tasks (conversation_id);
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS connector_name varchar(256);

--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS connector_name;
--rollback DROP INDEX IF EXISTS ix_tasks_conversation_id;
--rollback ALTER TABLE tasks DROP COLUMN IF EXISTS conversation_id;
--rollback DROP TABLE IF EXISTS messages;
--rollback DROP TABLE IF EXISTS conversations;
