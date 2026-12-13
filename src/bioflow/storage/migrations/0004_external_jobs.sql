CREATE TABLE IF NOT EXISTS external_jobs (
    run_id      TEXT NOT NULL REFERENCES runs(id),
    scheduler   TEXT NOT NULL,
    job_id      TEXT NOT NULL,
    log_path    TEXT,
    status      TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (run_id, scheduler, job_id)
);

CREATE INDEX IF NOT EXISTS idx_external_jobs_job_id ON external_jobs(job_id, scheduler);
