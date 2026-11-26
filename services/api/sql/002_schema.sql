-- Application schema. Idempotent: applied at API startup (Neon) and on first local container start.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS policy_chunks (
    id             TEXT PRIMARY KEY,
    doc_id         TEXT NOT NULL,
    doc_title      TEXT NOT NULL,
    section_path   TEXT NOT NULL,
    tiers          TEXT[] NOT NULL,
    content        TEXT NOT NULL,
    embed_text     TEXT NOT NULL,
    embedding      vector(384) NOT NULL,
    version        TEXT,
    effective_date DATE,
    category       TEXT,
    fts            tsvector GENERATED ALWAYS AS (to_tsvector('english', embed_text)) STORED
);
CREATE INDEX IF NOT EXISTS policy_chunks_embedding_hnsw ON policy_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS policy_chunks_fts ON policy_chunks USING gin (fts);
CREATE INDEX IF NOT EXISTS policy_chunks_tiers ON policy_chunks USING gin (tiers);

-- Simulated side effects. The UNIQUE idempotency key makes retries safe.
CREATE TABLE IF NOT EXISTS actions_log (
    id              BIGSERIAL PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,
    session_id      TEXT NOT NULL,
    customer_id     TEXT NOT NULL,
    action          TEXT NOT NULL,
    params          JSONB NOT NULL,
    reference_id    TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tickets (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    customer_id TEXT,
    reason      TEXT NOT NULL,
    summary     TEXT NOT NULL,
    priority    TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per agent turn for the observability drawer.
CREATE TABLE IF NOT EXISTS turn_traces (
    turn_id    TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    channel    TEXT NOT NULL,
    spans      JSONB NOT NULL,
    totals     JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS turn_traces_session ON turn_traces (session_id, created_at);

-- Chaos-menu fault flags per session. Kept in Postgres because serverless instances don't share memory.
CREATE TABLE IF NOT EXISTS chaos_flags (
    session_id TEXT PRIMARY KEY,
    flags      JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
