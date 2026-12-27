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

-- Milestone 4: keys and budgets. "IF NOT EXISTS" lets this run on an older log too.
CREATE TABLE IF NOT EXISTS api_keys (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL UNIQUE,
    key_hash    bytea NOT NULL UNIQUE,   -- the key itself is never stored
    budget_usd  numeric(14, 8) NOT NULL CHECK (budget_usd > 0),
    spent_usd   numeric(14, 8) NOT NULL DEFAULT 0,
    held_usd    numeric(14, 8) NOT NULL DEFAULT 0,  -- set aside for calls still running
    disabled    boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE requests ADD COLUMN IF NOT EXISTS key_id uuid REFERENCES api_keys (id);
-- What the try took from the budget. It can be more than cost_usd when the cost is unknown.
ALTER TABLE attempts ADD COLUMN IF NOT EXISTS charged_usd numeric(14, 8) NOT NULL DEFAULT 0;
