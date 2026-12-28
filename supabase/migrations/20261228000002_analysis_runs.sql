-- W2: Durable background analysis runs table owned by Postgres.

CREATE TABLE IF NOT EXISTS analysis_runs (
    id BIGSERIAL PRIMARY KEY,
    run_key TEXT NOT NULL UNIQUE,
    project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    model_digest TEXT NOT NULL DEFAULT '',
    rule_digest TEXT NOT NULL DEFAULT '',
    core_version TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'queued',
    attempt INTEGER NOT NULL DEFAULT 1,
    requested_by TEXT NOT NULL DEFAULT '',
    job_id TEXT NOT NULL DEFAULT '',
    error TEXT DEFAULT NULL,
    issue_count INTEGER DEFAULT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ DEFAULT NULL,
    completed_at TIMESTAMPTZ DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_analysis_runs_project_created
    ON analysis_runs (project_id, created_at DESC);

-- No policies: only the backend's service role may read or write runs.
ALTER TABLE analysis_runs ENABLE ROW LEVEL SECURITY;
