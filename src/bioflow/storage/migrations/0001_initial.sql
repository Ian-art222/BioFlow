-- BioFlow schema v1 (TDD 6.1). Logical schema implemented verbatim.
-- Timestamps are RFC3339 UTC text. JSON columns hold canonical JSON.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS project_meta (
    project_id      TEXT PRIMARY KEY,
    schema_version  INTEGER NOT NULL,
    revision        INTEGER NOT NULL DEFAULT 0,
    name            TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS modules (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    relpath     TEXT NOT NULL UNIQUE,
    profile     TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
    id            TEXT PRIMARY KEY,
    module_id     TEXT NOT NULL REFERENCES modules(id),
    logical_name  TEXT NOT NULL,
    method_type   TEXT,
    created_at    TEXT NOT NULL,
    UNIQUE (module_id, logical_name)
);

CREATE TABLE IF NOT EXISTS runs (
    id                 TEXT PRIMARY KEY,
    node_id            TEXT NOT NULL REFERENCES nodes(id),
    version            INTEGER NOT NULL,
    execution_status   TEXT NOT NULL,
    validation_status  TEXT NOT NULL DEFAULT 'unverified',
    review_status      TEXT NOT NULL DEFAULT 'exploratory',
    validity           TEXT NOT NULL DEFAULT 'unknown',
    invalidation_reason TEXT,
    script_ref         TEXT,
    method             TEXT,
    params_json        TEXT NOT NULL DEFAULT '{}',
    env_json           TEXT NOT NULL DEFAULT '{}',
    command_json       TEXT,
    input_complete     INTEGER NOT NULL DEFAULT 1,
    started_at         TEXT,
    ended_at           TEXT,
    evidence_json      TEXT NOT NULL DEFAULT '{}',
    created_at         TEXT NOT NULL,
    UNIQUE (node_id, version)
);

CREATE TABLE IF NOT EXISTS run_dependencies (
    parent_run_id  TEXT NOT NULL REFERENCES runs(id),
    child_run_id   TEXT NOT NULL REFERENCES runs(id),
    role           TEXT NOT NULL DEFAULT 'input',
    PRIMARY KEY (parent_run_id, child_run_id, role),
    CHECK (parent_run_id <> child_run_id)
);

CREATE TABLE IF NOT EXISTS artifacts (
    id                TEXT PRIMARY KEY,
    producing_run_id  TEXT REFERENCES runs(id),
    relpath           TEXT NOT NULL,
    kind              TEXT NOT NULL,
    ownership         TEXT NOT NULL DEFAULT 'owned',
    protected         INTEGER NOT NULL DEFAULT 0,
    fingerprint_json  TEXT NOT NULL DEFAULT '{}',
    storage_status    TEXT NOT NULL DEFAULT 'unknown',
    size_bytes        INTEGER,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_artifact_refs (
    run_id       TEXT NOT NULL REFERENCES runs(id),
    artifact_id  TEXT NOT NULL REFERENCES artifacts(id),
    role         TEXT NOT NULL,
    PRIMARY KEY (run_id, artifact_id, role)
);

CREATE TABLE IF NOT EXISTS branches (
    id           TEXT PRIMARY KEY,
    module_id    TEXT REFERENCES modules(id),
    name         TEXT NOT NULL UNIQUE,
    status       TEXT NOT NULL DEFAULT 'exploratory',
    created_at   TEXT NOT NULL,
    accepted_at  TEXT
);

CREATE TABLE IF NOT EXISTS branch_tips (
    branch_id  TEXT NOT NULL REFERENCES branches(id),
    run_id     TEXT NOT NULL REFERENCES runs(id),
    PRIMARY KEY (branch_id, run_id)
);

CREATE TABLE IF NOT EXISTS decisions (
    id             TEXT PRIMARY KEY,
    run_id         TEXT REFERENCES runs(id),
    branch_id      TEXT REFERENCES branches(id),
    type           TEXT NOT NULL,
    text           TEXT NOT NULL,
    evidence_json  TEXT NOT NULL DEFAULT '{}',
    review_status  TEXT NOT NULL DEFAULT 'exploratory',
    created_at     TEXT NOT NULL,
    reviewed_at    TEXT,
    reviewer       TEXT,
    CHECK (run_id IS NOT NULL OR branch_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS parameter_events (
    id              TEXT PRIMARY KEY,
    run_id          TEXT REFERENCES runs(id),
    module_id       TEXT NOT NULL REFERENCES modules(id),
    key             TEXT NOT NULL,
    old_value_json  TEXT,
    new_value_json  TEXT,
    observed_at     TEXT NOT NULL,
    evidence_json   TEXT NOT NULL DEFAULT '{}',
    confirmed       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS checkpoints (
    id             TEXT PRIMARY KEY,
    session_key    TEXT NOT NULL,
    module_id      TEXT REFERENCES modules(id),
    branch_id      TEXT REFERENCES branches(id),
    task_json      TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL,
    supersedes_id  TEXT REFERENCES checkpoints(id)
);

CREATE TABLE IF NOT EXISTS operation_plans (
    id             TEXT PRIMARY KEY,
    kind           TEXT NOT NULL,
    base_revision  INTEGER NOT NULL,
    request_json   TEXT NOT NULL DEFAULT '{}',
    plan_json      TEXT NOT NULL DEFAULT '{}',
    digest         TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'prepared',
    created_at     TEXT NOT NULL,
    expires_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_operations (
    id                         TEXT PRIMARY KEY,
    plan_id                    TEXT NOT NULL REFERENCES operation_plans(id),
    artifact_id                TEXT REFERENCES artifacts(id),
    old_relpath                TEXT NOT NULL,
    archive_relpath            TEXT NOT NULL,
    expected_fingerprint_json  TEXT NOT NULL DEFAULT '{}',
    phase                      TEXT NOT NULL DEFAULT 'pending',
    error                      TEXT,
    updated_at                 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plan_tokens (
    token       TEXT PRIMARY KEY,
    plan_id     TEXT NOT NULL REFERENCES operation_plans(id),
    scope       TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    digest      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    consumed_at TEXT
);

CREATE TABLE IF NOT EXISTS document_exports (
    id               TEXT PRIMARY KEY,
    kind             TEXT NOT NULL,
    relpath          TEXT NOT NULL,
    source_revision  INTEGER NOT NULL,
    sha256           TEXT NOT NULL,
    timestamp        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id           TEXT PRIMARY KEY,
    revision     INTEGER NOT NULL,
    actor        TEXT NOT NULL,
    interface    TEXT NOT NULL,
    action       TEXT NOT NULL,
    target_type  TEXT,
    target_id    TEXT,
    reason       TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS context_docs (
    id                  TEXT PRIMARY KEY,
    source_type         TEXT NOT NULL,
    source_id           TEXT,
    source_relpath      TEXT,
    source_fingerprint  TEXT,
    content             TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dep_parent ON run_dependencies(parent_run_id);
CREATE INDEX IF NOT EXISTS idx_dep_child ON run_dependencies(child_run_id);
CREATE INDEX IF NOT EXISTS idx_ref_artifact ON run_artifact_refs(artifact_id);
CREATE INDEX IF NOT EXISTS idx_artifact_relpath ON artifacts(relpath);
CREATE INDEX IF NOT EXISTS idx_artifact_run ON artifacts(producing_run_id);
CREATE INDEX IF NOT EXISTS idx_branch_status ON branches(status);
CREATE INDEX IF NOT EXISTS idx_runs_validity ON runs(validity, review_status);
CREATE INDEX IF NOT EXISTS idx_runs_node ON runs(node_id);
CREATE INDEX IF NOT EXISTS idx_events_revision ON events(revision);
CREATE INDEX IF NOT EXISTS idx_events_target ON events(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_plans_status ON operation_plans(status);
CREATE INDEX IF NOT EXISTS idx_context_docs_source ON context_docs(source_type, source_id);
