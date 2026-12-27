-- One row per request, and one row per try inside it.
-- There is no column for prompt or answer text, so private text cannot end up here.

CREATE TABLE IF NOT EXISTS requests (
    id          uuid PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    model       text NOT NULL,           -- what the caller asked for: auto, local or hosted
    task_type   text,                    -- json, quote, code, or empty for no check
    private     boolean NOT NULL,
    outcome     text NOT NULL DEFAULT 'started'
                CHECK (outcome IN ('started', 'passed', 'failed', 'unchecked', 'error')),
    total_ms    double precision
);

CREATE TABLE IF NOT EXISTS attempts (
    request_id         uuid NOT NULL REFERENCES requests (id) ON DELETE CASCADE,
    attempt            integer NOT NULL,  -- 1 is the first try
    route              text NOT NULL,     -- local or hosted
    upstream_model     text NOT NULL,
    simulated          boolean NOT NULL,
    latency_ms         double precision NOT NULL,
    prompt_tokens      integer,           -- empty means unknown, which is not the same as 0
    completion_tokens  integer,
    cost_usd           numeric(14, 8),    -- empty means unknown
    check_passed       boolean,           -- empty means not checked
    check_reason       text,
    check_ms           double precision,
    error              text,
    PRIMARY KEY (request_id, attempt)
);

CREATE INDEX IF NOT EXISTS requests_created_at ON requests (created_at);
