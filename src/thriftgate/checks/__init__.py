"""Checks: plain code that decides whether a model's answer is good enough."""

import time

from thriftgate.checks.code_check import CodeRunner
from thriftgate.checks.json_check import check_json
from thriftgate.checks.quote_check import check_quote
from thriftgate.checks.types import CheckReport, JsonTask, QuoteTask, Task


async def run_check(task: Task, answer: str, code_runner: CodeRunner) -> CheckReport:
    """Pick the check for this task type, run it and time it."""
    started = time.perf_counter()
    if isinstance(task, JsonTask):
        verdict = check_json(answer, task)
    elif isinstance(task, QuoteTask):
        verdict = check_quote(answer, task)
    else:
        verdict = await code_runner.run(answer, task.tests)
    return CheckReport(
        type=task.type,
        passed=verdict.passed,
        reason=verdict.reason,
        duration_ms=round((time.perf_counter() - started) * 1000, 1),
    )
