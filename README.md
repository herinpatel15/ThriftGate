# ThriftGate

An LLM gateway that tries the cheap model first. It sends a request to a larger model only
after a check on the small model's answer fails.

## The problem

Large hosted models cost money for every request, and private text leaves your computer. Small
local models are free to call and private, but they are often wrong. ThriftGate asks the small
model first, checks the answer with plain code, and pays for the large model only when that
check fails.

```
your app --> ThriftGate --> key has budget? -- no --> error
                               |
                               v
                          local model --> check -- pass --> answer
                                            | fail
                                            v
                          private? -- yes --> local answer, marked as failed
                                            | no
                                            v
                          hosted model --> check --> answer

Every try goes to Postgres: tokens, time, cost and check result. No prompt or answer text.
```

It is built with FastAPI, llama.cpp, Postgres and Docker. See [the plan](https://github.com/herinpatel15/ThriftGate/blob/main/docs/PLAN.md) for the
design decisions.

## Install

You need:

- Python 3.12 or newer
- [llama.cpp](https://github.com/ggml-org/llama.cpp) to run the local model
- Docker, for Postgres and the code check

On a Mac with [Homebrew](https://brew.sh): `brew install uv llama.cpp`, and install Docker Desktop.
The steps below were run on an Apple silicon Mac and on Linux. Windows is not tested.

```sh
uv tool install git+https://github.com/herinpatel15/ThriftGate.git
```

With pip, in a virtual environment:

```sh
python3 -m venv .venv && source .venv/bin/activate
pip install git+https://github.com/herinpatel15/ThriftGate.git
```

## Quick start

No API key is needed, and nothing here costs money. The hosted model is simulated until you
connect one.

**1. Make a folder and start the database**

```sh
mkdir my-gateway && cd my-gateway
thriftgate init
docker pull python:3.13-alpine
docker compose up -d --wait
```

**2. Start the local model** (terminal 1, keep it open)

```sh
llama-server -hf unsloth/Qwen3.5-2B-GGUF:Q4_K_M --no-mmproj --alias qwen3.5-2b --port 8081 -c 4096 --reasoning off
```

The first run downloads about 1.3 GB.

**3. Start the gateway** (terminal 2, in `my-gateway`)

```sh
thriftgate serve
```

**4. Ask a question** (terminal 3, in `my-gateway`)

```sh
export THRIFTGATE_KEY=$(thriftgate keys create --name me --budget-usd 1)

curl -s http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $THRIFTGATE_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"auto","task":{"type":"json"},"messages":[{"role":"user","content":"Give me a JSON object with keys city and country for Paris. Only JSON."}]}'
```

The answer has the model's text, token counts, and a `thriftgate` part that lists every try with
its check result, time and cost.

## Use it from your code

ThriftGate follows the OpenAI chat completions format, so the OpenAI Python library works
(`pip install openai`). Send the ThriftGate extras in `extra_body`.

```python
import os

from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key=os.environ["THRIFTGATE_KEY"])

response = client.chat.completions.create(
    model="auto",  # or "local" or "hosted"
    max_tokens=200,
    messages=[{"role": "user", "content": "Give me a JSON object with a city key. Only JSON."}],
    extra_body={"task": {"type": "json"}, "private": False},
)

print(response.choices[0].message.content)
print(response.model_extra["thriftgate"]["route"])  # which model wrote the answer
```

Only `model`, `messages`, `max_tokens`, `temperature`, `task` and `private` are supported.
Other options, such as streaming and tools, are refused with a clear error.

## Results

Measured on 27 December 2026 on an Apple silicon Mac (10 CPU cores) with Qwen3.5 2B, 4-bit:
30 tasks, each run once, one request at a time.

**Local model alone**

| Task type | Correct |
|---|---|
| Quote | 8/10 |
| Code | 4/10 |
| JSON | 2/10 |
| All | 14/30 (47%) |

- Median time 0.45 s. Slowest 5%: 5.97 s.
- The check passed 17 answers, but only 14 were correct. **3 wrong answers got through.** They
  were JSON with the right keys and types but wrong numbers or dates.
- In the routed setup, 12 of 30 requests (40%) failed the check and moved up.

**Not measured yet:** the hosted model was simulated, so there is no real cost, quality or speed
number for "hosted only" or "routed". This project does not yet show that routing saves money.
This run used the model's default randomness. The replay now uses temperature 0, so a new run
can give different numbers.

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
thriftgate keys create --name my-app --budget-usd 1
thriftgate keys list
thriftgate keys set-budget --name my-app --budget-usd 2
thriftgate keys disable --name my-app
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

## Replay and report

The replay sends the same 30 made-up tasks (10 JSON, 10 quote, 10 code) through three setups:
local only, hosted only, and routed. The gateway must be running.

```sh
thriftgate replay
```

It writes `report.md` and `results.jsonl` to a new folder in `reports/`. By default each task
runs 3 times in each setup, which is 270 requests.

| Option | Use |
|---|---|
| `--repeats 1` | A quicker run |
| `--only json` | Only tasks whose id starts with `json`, `quote` or `code` |
| `--setups local` | Only some of the setups: `local`, `hosted`, `auto` |
| `--pause 5` | Wait 5 seconds between requests, if the provider limits your speed |

- With the simulated hosted model, the report says clearly that it is only a test run.
- With a real hosted model, the replay first shows the highest possible cost and asks you to
  type `yes`. The key also needs enough budget.
- Each task has two tests. The gateway uses the **check** to decide. The **grade** is stricter,
  the gateway never sees it, and it decides if the answer is counted as correct. The report
  shows how many wrong answers the check let through.
- `results.jsonl` holds the answers too, because the tasks are made up. If you write tasks with
  private text, do not commit that file.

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
2. Run `thriftgate init` if you have no `.env` yet, then fill in the `HOSTED_` lines in `.env`. Copy the two prices
   from the provider's price page.
3. Restart the gateway.

Git ignores `.env`. Never paste a key into a chat, a commit or a screenshot.

The provider needs an OpenAI-compatible chat completions API. This path is tested with
fake replies only. It has not been run against a real provider yet.

## If something goes wrong

| You see | Do this |
|---|---|
| `Cannot reach the local model. Is it running?` | Start quick start step 2, and wait for the download to finish. |
| `address already in use` | Another program uses that port. Stop it, or change the port. If you change 8081, set `LOCAL_BASE_URL` in `.env` too. |
| `Cannot reach Postgres` | Open Docker Desktop, then run `docker compose up -d --wait`. |
| `Docker could not start the check` | Open Docker Desktop, wait until it is running, then run `docker pull python:3.13-alpine`. |
| `Send a valid ThriftGate key` | Run the `export THRIFTGATE_KEY=...` line from quick start step 4 in the same terminal. |
| `A key named me already exists` | Use another name, such as `--name me2`. |
| `The budget of this key is too small for the replay` | Raise it: `thriftgate keys set-budget --name me --budget-usd 5`. |
| `The local model took too long` | The Mac is short of memory or busy. Close other apps, or use `unsloth/Qwen3.5-0.8B-GGUF:Q4_K_M` in quick start step 2. |

## What does not work yet

- No measured results with a real hosted model yet.
- A JSON schema check cannot see a wrong value, such as a wrong total.
- The gateway runs directly on your computer, not in Docker. In a container it would need
  control of Docker to check code, which is as powerful as full access to the machine.
  Only Postgres and the code checks use containers.
- The quote check finds invented quotes. It cannot tell if a real quote answers the question.
- The code check is only as good as the tests you send. Code written on purpose to trick it
  could still pass.
- No streaming, tool calls or images. The gateway rejects these requests with a clear error.
- No encryption (HTTPS) and no rate limit. The gateway listens on your own machine only, so do not put it on the internet.

## Tests on GitHub

`.github/workflows/test.yml` runs the style check and all tests, with real Postgres and Docker,
on every push. It fails if any test is skipped.

## Work on the code

```sh
git clone https://github.com/herinpatel15/ThriftGate.git
cd ThriftGate
docker pull python:3.13-alpine
docker compose up -d --wait
uv run pytest
```

You should see `170 passed`. Some tests are skipped if Docker or Postgres is not running.
The tests use fake models, so they need no model and no key.

In this folder, put `uv run` before each command, such as `uv run thriftgate serve`. These demos
need the gateway, the local model and `THRIFTGATE_KEY`:

```sh
uv run python scripts/try_checks.py
uv run python scripts/try_routing.py
uv run python scripts/try_budget.py
sh scripts/show_log.sh
```

See [CONTRIBUTING.md](https://github.com/herinpatel15/ThriftGate/blob/main/CONTRIBUTING.md)
before you open a pull request.

## Five interview questions

**1. Why check with code and not ask another model to judge?**
Code checks are free, take a fraction of a second for JSON and quotes, and give the same result
every time. A model judge costs money or time and can be wrong too. The limit is that code can
only check what has a clear rule. In my run, three wrong JSON answers passed because a schema
checks the shape and not the truth. For those tasks I would add rules, such as "total equals
price times count", or check a sample of passed answers with a stronger model.

**2. How do you stop two requests from spending the same money?**
Checking the budget first and charging later has a race. Before a paid call, one `UPDATE`
statement both checks that enough is left and holds the highest possible cost. Postgres locks
the row, so requests are handled one after another. After the call, the real cost replaces the
hold. A test sends 20 holds at once and exactly 5 fit.

**3. What happens when something breaks?**
I separate "the answer failed" from "I could not check it". Only a failed check moves a request
up. If the local model, Docker or Postgres is down, the caller gets an error and no paid call is
made. The log row is written before the model call. If a paid call times out, I do not know if
the provider billed it, so the budget counts the highest cost.

**4. How do you keep private data private, and run untrusted code safely?**
A private request is refused or kept local at the start, and checked again just before any
hosted call. The local address must be this machine. The log has no column for text. Model code
runs in a new container with no network, a read-only file system, a non-root user, and limits on
memory, processes and time. A container is not a perfect wall: for hostile users I would use a
stronger sandbox, such as a small virtual machine.

**5. Did it save money?**
I cannot say yet, because the hosted model was simulated. The replay measures cost together with
quality and slow requests, because a saving that loses quality is a trade and not a free gain.
What I can say is that the small model alone got 47% right on my 30 tasks, and 40% of routed
requests would have gone to the paid model.

## License

[MIT](https://github.com/herinpatel15/ThriftGate/blob/main/LICENSE)
