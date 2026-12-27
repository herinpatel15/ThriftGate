# ThriftGate

An LLM gateway that tries the cheap model first. It sends a request to a larger model only
after a check on the small model's answer fails.

**Status: milestone 4 of 6.** The gateway checks each answer, moves a failed one up to the
hosted model, keeps private requests on this machine, logs every try in Postgres, and stops a
key when its budget is spent. The cost report comes next. See [the plan](docs/PLAN.md).

## Run it on a Mac

You need [Homebrew](https://brew.sh). No API key is needed, and nothing here costs money.

**1. Install the tools**

```sh
brew install uv llama.cpp
```

`uv` installs Python packages. `llama.cpp` runs the local model.

Then open Docker Desktop. Download the image for the code check once, and start the database:

```sh
docker pull python:3.13-alpine
docker compose up -d --wait
```

**2. Run the tests** (from this folder)

```sh
uv run pytest
```

You should see `125 passed`. The tests use fake models, so they need no model and no key.
If Docker is not running, you will see `103 passed, 22 skipped` instead.

**3. Start the local model** (terminal 1, keep it open)

```sh
llama-server -hf unsloth/Qwen3.5-2B-GGUF:Q4_K_M --no-mmproj --alias qwen3.5-2b --port 8081 -c 4096 --reasoning off
```

The first run downloads about 1.3 GB.

**4. Start the gateway** (terminal 2, from this folder, keep it open)

```sh
uv run uvicorn --factory thriftgate.app:create_app --port 8000
```

**5. Ask a question** (terminal 3, from this folder)

```sh
export THRIFTGATE_KEY=$(uv run python -m thriftgate.keys create --name me --budget-usd 1)

curl -s http://127.0.0.1:8000/healthz

curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $THRIFTGATE_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"local","messages":[{"role":"user","content":"Give me a JSON object with keys city and country for Paris. Only JSON."}]}'
```

The first line makes a ThriftGate key with a budget of $1 and keeps it in this terminal. It is
not a provider key. If you close the terminal, make a new one with another name.

The health check should say `"database":"up"` and `"local":"up"`. The answer should contain the model's text, a
`usage` part with token counts, and a `thriftgate` part that lists every try with its time
and cost. The exact text and time will differ on your machine.

Change `"model":"local"` to `"model":"hosted"` and ask again. The answer starts with
`[SIMULATED]`, because no provider is connected yet.

**6. Try the checks, the routing and the log**

```sh
uv run python scripts/try_checks.py
uv run python scripts/try_routing.py
uv run python scripts/try_budget.py
sh scripts/show_log.sh
```

`try_checks.py` sends five small tasks and prints `PASS` or `FAIL` for each one, with the reason. The
second task asks for a table and then checks for JSON, so it should fail.

`try_routing.py` shows one request that stays local, one that moves up, one that is kept
private, and one that is refused. `try_budget.py` spends a small budget with a pretend model
and pretend prices, so it costs nothing. `show_log.sh` prints the last 10 tries from Postgres.

Press Ctrl+C in terminals 1 and 2 to stop. `docker compose stop` stops the database and keeps
its data.

## Routing

| `model` | What happens |
|---|---|
| `auto` | Local first. If the check fails, the hosted model gets one try. Without a `task` there is nothing to check, so it stays local. |
| `local` | Local only. |
| `hosted` | Hosted only. |

Add `"private": true` to keep a request on this machine. If its check fails, you get the local
answer back with `"kept_private": true`. A private request to `hosted` is refused with error 403.

Only a failed check moves a request up. If the local model is down, a check cannot run, or the
log cannot be written, you get an error and no paid call is made.

## Keys and budgets

Every request needs a ThriftGate key in the header `Authorization: Bearer tg-...`.

```sh
uv run python -m thriftgate.keys create --name my-app --budget-usd 1
uv run python -m thriftgate.keys list
uv run python -m thriftgate.keys set-budget --name my-app --budget-usd 2
uv run python -m thriftgate.keys disable --name my-app
```

- The budget is a total, not a monthly amount. Raise it with `set-budget`.
- When it is spent, every request with that key gets error 402 before any model runs.
- Before each paid call, the gateway holds the highest cost it could have. If too little is
  left, `auto` returns the local answer with `"over_budget": true`, and `hosted` gives error 402.
  A lower `max_tokens` makes this amount smaller.
- After the call, the real cost replaces the held amount. If the real cost is unknown, for
  example after a timeout, the held amount counts as spent.
- The simulated model costs nothing, so it never uses the budget.
- Run only one gateway for each database. At startup it counts money left on hold as spent.

This limit is a safety net and not a replacement for the spending limit at the provider.

## The log

Postgres has one row per request and one row per try, with tokens, time, cost and the check
result. There is no column for prompt or answer text. Local cost is 0 because it counts provider
charges only, not electricity. An empty cost means unknown, for example for the simulated model
or a hosted call that failed. Costs use the full prices you set, without cache discounts.

## Checks

Add a `task` to a request, and the answer comes back with a result in `thriftgate.check`.

| Task | Example | Passes when |
|---|---|---|
| `json` | `{"type":"json","json_schema":{"required":["city"]}}` | The whole answer is valid JSON and fits the schema. The schema is optional. |
| `quote` | `{"type":"quote","source":"the full text"}` | The answer is an exact quote from the source, at least 3 words long. |
| `code` | `{"type":"code","tests":"assert add(2, 3) == 5"}` | The code passes your assert lines inside a locked-down Docker container. |

- The gateway does not add `source` or `tests` to the prompt. Put what the model needs in
  `messages` yourself.
- A failed check still returns the answer, with `"passed": false`.
- If a check cannot run, for example because Docker is stopped, you get error 503. That is
  not a failed check, so it will never cause a paid call.

## Connect a real hosted model (optional, can cost money)

1. Set a spending limit on the provider's website first.
2. Run `cp .env.example .env`, then fill in the `HOSTED_` lines in `.env`. Copy the two prices
   from the provider's price page.
3. Restart the gateway.

Git ignores `.env`. Never paste a key into a chat, a commit or a screenshot.

The provider needs an OpenAI-compatible chat completions API. This path is tested with
fake replies only. It has not been run against a real provider yet.

## If something goes wrong

| You see | Do this |
|---|---|
| `Cannot reach the local model. Is it running?` | Start step 3, and wait for the download to finish. |
| `address already in use` | Another program uses that port. Stop it, or change the port. If you change 8081, set `LOCAL_BASE_URL` in `.env` too. |
| `Cannot reach Postgres` | Open Docker Desktop, then run `docker compose up -d --wait`. |
| `Docker could not start the check` | Open Docker Desktop, wait until it is running, then run `docker pull python:3.13-alpine`. |
| `Send a valid ThriftGate key` | Run the `export THRIFTGATE_KEY=...` line from step 5 in the same terminal. |
| `A key named me already exists` | Use another name, such as `--name me2`. |
| `The local model took too long` | The Mac is short of memory or busy. Close other apps, or use `unsloth/Qwen3.5-0.8B-GGUF:Q4_K_M` in step 3. |

## What does not work yet

- No report yet.
- The quote check finds invented quotes. It cannot tell if a real quote answers the question.
- The code check is only as good as the tests you send. Code written on purpose to trick it
  could still pass.
- No streaming, tool calls or images. The gateway rejects these requests with a clear error.
- No encryption (HTTPS) and no rate limit. The gateway listens on your own machine only, so do not put it on the internet.
