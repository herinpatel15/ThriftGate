# ThriftGate

An LLM gateway that tries the cheap model first. It will send a request to a larger
model only after a check on the small model's answer fails.

**Status: milestone 2 of 6.** One API works in front of a local model and a hosted
model, and it can check an answer as JSON, as a quote or as Python code. You choose the
model yourself for now. Automatic escalation, budgets, logging and the cost report come next. See [the plan](docs/PLAN.md).

## Run it on a Mac

You need [Homebrew](https://brew.sh). No API key is needed, and nothing here costs money.

**1. Install the tools**

```sh
brew install uv llama.cpp
```

`uv` installs Python packages. `llama.cpp` runs the local model.

For the code check, also open Docker Desktop and download a small Python image once:

```sh
docker pull python:3.13-alpine
```

**2. Run the tests** (from this folder)

```sh
uv run pytest
```

You should see `79 passed`. The tests use fake models, so they need no model and no key.
If Docker is not running, you will see `64 passed, 15 skipped` instead.

**3. Start the local model** (terminal 1, keep it open)

```sh
llama-server -hf unsloth/Qwen3.5-2B-GGUF:Q4_K_M --no-mmproj --alias qwen3.5-2b --port 8081 -c 4096 --reasoning off
```

The first run downloads about 1.3 GB.

**4. Start the gateway** (terminal 2, from this folder, keep it open)

```sh
uv run uvicorn --factory thriftgate.app:create_app --port 8000
```

**5. Ask a question** (terminal 3)

```sh
curl -s http://127.0.0.1:8000/healthz

curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"local","messages":[{"role":"user","content":"Give me a JSON object with keys city and country for Paris. Only JSON."}]}'
```

The health check should say `"local":"up"`. The answer should contain the model's text, a
`usage` part with token counts, and a `thriftgate` part with `"route":"local"` and the time
in milliseconds. The exact text and time will differ on your machine.

Change `"model":"local"` to `"model":"hosted"` and ask again. The answer starts with
`[SIMULATED]`, because no provider is connected yet.

**6. Try the checks**

```sh
uv run python scripts/try_checks.py
```

It sends five small tasks and prints `PASS` or `FAIL` for each one, with the reason. The
second task asks for a table and then checks for JSON, so it should fail.

Press Ctrl+C in terminals 1 and 2 to stop.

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
2. Run `cp .env.example .env`, then fill in the `HOSTED_` lines in `.env`.
3. Restart the gateway.

Git ignores `.env`. Never paste a key into a chat, a commit or a screenshot.

The provider needs an OpenAI-compatible chat completions API. This path is tested with
fake replies only. It has not been run against a real provider yet.

## If something goes wrong

| You see | Do this |
|---|---|
| `Cannot reach the local model. Is it running?` | Start step 3, and wait for the download to finish. |
| `address already in use` | Another program uses that port. Stop it, or change the port. If you change 8081, set `LOCAL_BASE_URL` in `.env` too. |
| `Docker could not start the check` | Open Docker Desktop, wait until it is running, then run `docker pull python:3.13-alpine`. |
| `The local model took too long` | The Mac is short of memory or busy. Close other apps, or use `unsloth/Qwen3.5-0.8B-GGUF:Q4_K_M` in step 3. |

## What does not work yet

- No automatic routing, budgets, private marker, database or report.
- The quote check finds invented quotes. It cannot tell if a real quote answers the question.
- The code check is only as good as the tests you send. Code written on purpose to trick it
  could still pass.
- No streaming, tool calls or images. The gateway rejects these requests with a clear error.
- No login. The gateway listens on your own machine only, so do not put it on the internet.
