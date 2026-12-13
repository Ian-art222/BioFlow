CREATE TABLE IF NOT EXISTS run_requests (
    operation TEXT NOT NULL CHECK (operation IN ('register', 'finish')),
    request_key TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs(id),
    receipt_json TEXT NOT NULL,
    PRIMARY KEY (operation, request_key)
);
