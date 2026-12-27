# ThriftGate plan

## How the finished system works

```
your app
   |  one API
   v
ThriftGate --> budget left for this key? -- no --> stop with an error
   | yes
   v
local model --> check the answer -- pass --> return it
                     | fail
                     v
             marked private? -- yes --> return "check failed", never leave the machine
                     | no
                     v
             hosted model --> check again --> return it

Every attempt is saved in Postgres: tokens, time, cost, pass or fail.
```

## Milestones

| # | What we build | Finished when |
|---|---|---|
| 1 | One API for a local and a hosted model | The same request works for `local` and `hosted` |
| 2 | Checks: valid JSON, quote exists in the source, code tests pass | Good and bad answers are told apart in tests |
| 3 | Automatic escalation, private marker, Postgres log | A failed check moves up; a private task never does |
| 4 | Budgets per key | A key with no money left is stopped before any model call |
| 5 | Replay tool and report | One report shows cost, pass rate and slowest 5% latency for local only, hosted only and routed |
| 6 | CI, final README, five interview questions | A stranger can run it from the README |

## Folders

Files marked with a number arrive in that milestone. All six milestones are built.

```
thriftgate/
  pyproject.toml            packages and tool settings
  uv.lock                   exact package versions
  .env.example              settings to copy; no secrets
  src/thriftgate/
    config.py               reads settings, stops early if one is missing
    schemas.py              shape of requests and responses
    backends.py             talks to a model: local, hosted or simulated
    app.py                  the API
    checks/                 json, quote and code checks
    router.py               try, check, escalate
    store.py, schema.sql    Postgres log and budgets
    keys.py                 make keys and set their budgets
    replay.py, report.py    runs the fixed tasks and writes the report
  tasks/tasks.json          the fixed set of 30 tasks
  reports/                  one folder for each replay
  compose.yaml              runs Postgres
  .github/workflows/        tests on GitHub
  scripts/                  small demos and a log viewer
  tests/
  docs/PLAN.md
```

## Main decisions and why

1. **Use the OpenAI request format.** llama.cpp already speaks it and so do many providers.
   One class covers both sides, and other apps can use the gateway by changing one address.
2. **llama.cpp, not vLLM.** llama.cpp runs well on an Apple silicon Mac. vLLM is aimed at
   servers with large GPUs.
3. **Start with Qwen3.5 2B, 4-bit.** It is a 1.3 GB file under the Apache-2.0 licence. It is
   small enough for most Macs, and weak enough that some checks should fail, which is what
   this project needs. We can change it with one setting.
4. **A simulated hosted model until there is a key.** It lets us build and test everything
   for free. It cannot tell us about quality, speed or cost, so the final report needs a real
   hosted model. The simulator is marked in every response and reports no token counts.
5. **Checks are plain code, not another model.** Code checks are free, fast and give the same
   result each time. The limit is that they only work for tasks with a clear right or wrong.
6. **Code answers will run in Docker with no network.** Code written by a model is not trusted.
7. **"Failed" and "could not check" are different.** A failed check will lead to a paid call. A
   stopped Docker gives an error instead, so a local problem never costs money.
8. **JSON must be exact.** JSON inside ``` marks fails, because a program that reads the answer
   would fail too. For code we take the first ``` block, because models nearly always add one.
9. **Prompt text is not logged by default.** Error messages also leave out the provider's error
   body, because it can repeat the prompt.
10. **The log is written before and during the work, not after.** If Postgres is down, the
   request stops before any model call. This way no paid call is missing from the cost report.
   The price is that the gateway needs Postgres to run.
11. **Private is checked twice.** Once when the request arrives and again just before a hosted
   call. The local address must also be this machine, or the gateway will not start.
12. **Hold the highest possible cost before a paid call.** If we only checked the budget first
   and paid later, two requests at the same moment could both spend the last dollar. One
   Postgres statement checks and holds the money together. The price is that a request can be
   stopped a little before the budget is fully used.
13. **When the cost is unknown, assume the worst.** A budget that is a little too strict is
   better than one that can be passed.
14. **A check is not the same as the truth.** A check that passes can still let a wrong answer
   through. So every replay task also has a stricter grade that the gateway never sees. The
   report counts the difference, because those mistakes are the hidden cost of routing.
15. **The replay is made fair on purpose.** The setups take turns at going first, the first call
   does not count, and every prompt starts with a different line so that llama.cpp cannot reuse
   earlier work.
16. **The gateway itself does not run in Docker.** It would need the Docker socket to check
   code, and that gives a container full control of the computer. Compose runs Postgres only.
17. **Report quality as well as cost.** In the WorkX summary in the project brief, cloud tokens
   fell 42.61% but the mean score fell from 95.53 to 86.44. A saving without the quality number
   hides the trade.
