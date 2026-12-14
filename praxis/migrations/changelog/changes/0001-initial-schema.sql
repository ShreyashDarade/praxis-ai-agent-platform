--liquibase formatted sql

--changeset praxis:0001-initial-schema
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS tasks (
    id varchar(36) PRIMARY KEY,
    correlation_id varchar(36) NOT NULL,
    intent_text text NOT NULL,
    status varchar(32) NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS attachments (
    id varchar(36) PRIMARY KEY,
    mime_type varchar(128) NOT NULL,
    source varchar(512) NOT NULL,
    size_bytes integer NOT NULL DEFAULT 0,
    status varchar(32) NOT NULL DEFAULT 'uploaded',
    uploaded_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS skills (
    id varchar(36) PRIMARY KEY,
    name varchar(256) NOT NULL,
    risk varchar(16) NOT NULL,
    synthesized boolean NOT NULL DEFAULT false,
    inputs_schema json NOT NULL DEFAULT '{}',
    outputs_schema json NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL,
    CONSTRAINT skills_name_key UNIQUE (name)
);

CREATE TABLE IF NOT EXISTS health_history (
    id varchar(36) PRIMARY KEY,
    component varchar(128) NOT NULL,
    healthy boolean NOT NULL,
    detail text NOT NULL DEFAULT '',
    checked_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS vector_chunks (
    id varchar(36) PRIMARY KEY,
    doc_id varchar(512) NOT NULL,
    content text NOT NULL,
    embedding vector(384) NOT NULL,
    chunk_metadata json NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_vector_chunks_doc_id ON vector_chunks (doc_id);

CREATE TABLE IF NOT EXISTS graph_edges (
    id varchar(36) PRIMARY KEY,
    source varchar(512) NOT NULL,
    relation varchar(128) NOT NULL,
    target varchar(512) NOT NULL,
    edge_metadata json NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_graph_edges_source ON graph_edges (source);
CREATE INDEX IF NOT EXISTS ix_graph_edges_target ON graph_edges (target);

--rollback DROP TABLE IF EXISTS graph_edges;
--rollback DROP TABLE IF EXISTS vector_chunks;
--rollback DROP TABLE IF EXISTS health_history;
--rollback DROP TABLE IF EXISTS skills;
--rollback DROP TABLE IF EXISTS attachments;
--rollback DROP TABLE IF EXISTS tasks;
