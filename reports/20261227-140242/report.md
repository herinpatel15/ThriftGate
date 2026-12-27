# ThriftGate replay report

> **This is a test run, not a result.** The hosted model was simulated, so every
> number marked with * is meaningless. Only the local numbers are real. Connect a
> real hosted model and run the replay again before you share anything.

| Setup | Correct | Provider cost | Slowest 5% | Median | Moved up | Errors |
|---|---|---|---|---|---|---|
| Local only | 14/30 (47%) | $0.000000 | 5.97 s | 0.45 s | - | 0 |
| Hosted only* | 0/30 (0%)* | unknown* | 0.19 s* | 0.01 s* | - | 0 |
| Routed* | 12/30 (40%)* | unknown* | 5.72 s* | 0.40 s* | 12/30 (40%) | 0 |

## Can we trust the checks?

The gateway sees only its own check. Afterwards, a stricter grade looks for the right
answer. "Missed" counts wrong answers that the check let through.

| Setup | Check passed | Correct | Missed |
|---|---|---|---|
| Local only | 17/30 (57%) | 14/30 (47%) | 3 |
| Hosted only* | 0/30 (0%)* | 0/30 (0%)* | 0* |
| Routed* | 18/30 (60%)* | 12/30 (40%)* | 6* |

## Correct answers by task type

| Setup | code | json | quote |
|---|---|---|---|
| Local only | 4/10 (40%) | 2/10 (20%) | 8/10 (80%) |
| Hosted only* | 0/10 (0%) | 0/10 (0%) | 0/10 (0%) |
| Routed* | 2/10 (20%) | 2/10 (20%) | 8/10 (80%) |

## How this was measured

- Date: 2026-12-27 14:02 UTC
- Computer: Darwin arm64, 10 CPU cores
- Models: qwen3.5-2b, simulated-hosted
- Tasks: 30 from tasks/tasks.json, each run 1 time(s) per setup
- Time is what the caller waited: the model, the check and any second try.
- "Slowest 5%" is the 95th percentile: 95% of the requests were at least this fast.
- Provider cost leaves out electricity and hardware. Local answers count as $0.
- Requests ran one at a time. Errors count as not correct.
- The tasks were written for this project and are few, so small differences between
  setups can be luck. The numbers hold only for these tasks, models and this computer.
