#!/bin/sh
# Show the last 10 tries from the request log. Run it from the project folder.
docker compose exec -T db psql -U thriftgate -c "
SELECT to_char(r.created_at, 'HH24:MI:SS') AS utc_time, k.name AS key, r.model, r.private, r.outcome,
       a.attempt AS try, a.route, a.prompt_tokens AS tok_in, a.completion_tokens AS tok_out,
       a.latency_ms AS ms, a.cost_usd, a.charged_usd, a.check_passed AS passed
FROM requests r LEFT JOIN attempts a ON a.request_id = r.id
     LEFT JOIN api_keys k ON k.id = r.key_id
ORDER BY r.created_at DESC, a.attempt DESC
LIMIT 10"
