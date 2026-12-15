--liquibase formatted sql

--changeset praxis:0013-custom-agents
-- Specialists a tenant defines from the console (Build > Agents): instructions plus a
-- chosen set of read-only skills and a budget. Built-in specialists stay in code.
CREATE TABLE IF NOT EXISTS custom_agents (
    id varchar(36) PRIMARY KEY,
    tenant_id varchar(36) NOT NULL,
    name varchar(64) NOT NULL,
    description text NOT NULL DEFAULT '',
    instructions text NOT NULL DEFAULT '',
    tools json NOT NULL DEFAULT '[]',
    required_permissions json NOT NULL DEFAULT '[]',
    supported_connectors json NOT NULL DEFAULT '[]',
    keywords json NOT NULL DEFAULT '[]',
    model_purpose varchar(64) NOT NULL DEFAULT 'planning',
    default_budget json NOT NULL DEFAULT '{}',
    version integer NOT NULL DEFAULT 1,
    created_by varchar(36),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_custom_agents_tenant_name UNIQUE (tenant_id, name)
);
CREATE INDEX IF NOT EXISTS ix_custom_agents_tenant ON custom_agents (tenant_id);

--rollback DROP TABLE IF EXISTS custom_agents;
