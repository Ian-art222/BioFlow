-- Schema v2 (P1): environment observations and search-index metadata.
-- The FTS5 virtual table itself is created at runtime so installations whose
-- SQLite lacks the trigram tokenizer can fall back to unicode61.

CREATE TABLE IF NOT EXISTS environment_observations (
    id           TEXT PRIMARY KEY,
    run_id       TEXT REFERENCES runs(id),
    module_id    TEXT REFERENCES modules(id),
    probe        TEXT NOT NULL,
    command_json TEXT NOT NULL DEFAULT '[]',
    status       TEXT NOT NULL DEFAULT 'observed',
    exit_code    INTEGER,
    output       TEXT,
    parsed_json  TEXT NOT NULL DEFAULT '{}',
    observed_at  TEXT NOT NULL,
    confirmed    INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_env_observations_run
    ON environment_observations(run_id);
CREATE INDEX IF NOT EXISTS idx_env_observations_module
    ON environment_observations(module_id);

CREATE TABLE IF NOT EXISTS context_index_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
