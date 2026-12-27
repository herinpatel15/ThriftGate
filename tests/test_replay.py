"""Tests for the tasks, the replay tool and the report. Expected numbers are worked out by hand."""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_app import AUTH, FakeBackend, MemoryStore
from test_code_check import IMAGE, needs_docker

from thriftgate.app import create_app
from thriftgate.backends import BackendError, SimulatedBackend
from thriftgate.checks import run_check
from thriftgate.checks.code_check import DockerCodeRunner
from thriftgate.config import Settings
from thriftgate.replay import ReplayError, ReplayTask, highest_cost, load_tasks, replay
from thriftgate.report import Result, build_report, percentile, summarise

TASKS = load_tasks(Path(__file__).parent.parent / "tasks" / "tasks.json")
RUNNER = DockerCodeRunner(image=IMAGE, timeout_seconds=5)
SETUPS = ["local", "hosted", "auto"]

# The check wants any whole number. The grade wants 5.
NUMBER_TASK = ReplayTask(
    id="json-five",
    prompt="Give me five.",
    max_tokens=10,
    check={"type": "json", "json_schema": {"type": "integer"}},
    grade={"type": "json", "json_schema": {"const": 5}},
    reference="5",
)


def passes(check, answer):
    return asyncio.run(run_check(check, answer, RUNNER)).passed


# --- The task file ---


def test_the_task_set_is_complete():
    assert len({t.id for t in TASKS}) == len(TASKS) == 30
    for kind in ("json", "quote", "code"):
        assert sum(t.check.type == kind and t.grade.type == kind for t in TASKS) == 10


@pytest.mark.parametrize("task", [t for t in TASKS if t.check.type != "code"], ids=lambda t: t.id)
def test_every_reference_answer_passes(task):
    assert passes(task.check, task.reference)
    assert passes(task.grade, task.reference)
    assert not passes(task.grade, "a wrong answer")


@needs_docker
def test_every_reference_program_passes():
    async def grade_all():
        tasks = [t for t in TASKS if t.check.type == "code"]
        return {t.id: (await RUNNER.run(t.reference, t.grade.tests)).passed for t in tasks}

    assert all(asyncio.run(grade_all()).values())


# --- The replay ---


def run_replay(local, hosted, tasks=(NUMBER_TASK,), repeats=1, budget="1"):
    settings = Settings(
        _env_file=None,
        hosted_mode="simulated",
        hosted_input_usd_per_mtok=1,
        hosted_output_usd_per_mtok=10,
    )
    app = create_app(settings, {"local": local, "hosted": hosted}, RUNNER, MemoryStore(budget))
    with TestClient(app, headers=AUTH) as client:
        results = replay(client, tasks, SETUPS, repeats, RUNNER)
    return {setup: [r for r in results if r.setup == setup] for setup in SETUPS}


def test_three_setups_with_known_answers():
    results = run_replay(FakeBackend("small", "not json"), FakeBackend("big", "5"), repeats=2)
    local, hosted, routed = (summarise(results[s]) for s in SETUPS)
    assert (local.runs, local.correct, local.cost_usd) == (2, 0, 0)
    # Each hosted call: 2 tokens in at $1 and 3 out at $10 per million.
    assert (hosted.correct, hosted.cost_usd) == (2, pytest.approx(2 * 0.000032))
    assert (routed.correct, routed.escalated) == (2, 2)
    assert routed.cost_usd == pytest.approx(2 * 0.000032)
    assert results["auto"][0].models == ("small", "big")
    assert results["auto"][0].prompt_tokens == 4


def test_a_wrong_answer_that_passes_the_check_is_counted_as_missed():
    routed = summarise(run_replay(FakeBackend("small", "7"), FakeBackend("big", "5"))["auto"])
    assert (routed.check_passed, routed.correct, routed.missed, routed.escalated) == (1, 0, 1, 0)


@pytest.mark.parametrize(("maybe_billed", "unknown"), [(True, 1), (False, 0)])
def test_a_hosted_error_is_a_result(maybe_billed, unknown):
    hosted = FakeBackend("big")
    hosted.error = BackendError("The hosted model failed", maybe_billed=maybe_billed)
    summary = summarise(run_replay(FakeBackend("small", "5"), hosted)["hosted"])
    assert (summary.errors, summary.correct, summary.unknown_costs) == (1, 0, unknown)


def test_a_budget_that_is_too_small_stops_the_replay():
    with pytest.raises(ReplayError, match="budget"):
        run_replay(FakeBackend("small", "no"), FakeBackend("big", "5"), budget="0.00001")


def test_every_run_starts_with_a_different_line():
    seen = []

    class Recorder(FakeBackend):
        async def complete(self, messages, max_tokens, temperature):
            seen.append(messages[0].content.splitlines()[0])
            return await super().complete(messages, max_tokens, temperature)

    run_replay(Recorder("small", "5"), Recorder("big", "5"), repeats=3)
    assert len(set(seen)) == len(seen) == 1 + 3 * 3


def test_highest_cost_by_hand():
    settings = Settings(
        _env_file=None,
        hosted_mode="real",
        hosted_base_url="https://example.test/v1",
        hosted_model="m",
        hosted_api_key="k",
        hosted_input_usd_per_mtok=0,
        hosted_output_usd_per_mtok=1_000_000,  # one dollar per token out
    )
    # 10 tokens at most, for hosted and routed, 3 times. Local is free.
    assert highest_cost([NUMBER_TASK], SETUPS, 3, settings) == 60


# --- The report ---


def test_percentile_by_hand():
    values = list(range(1, 21))
    assert percentile(values, 95) == 19
    assert percentile(values, 50) == 10
    assert percentile([7], 95) == 7


def result(setup, correct, seconds, cost):
    return Result(
        setup, "t", "json", 0, seconds, correct, correct, False, False, 1, 1, cost, ("m",), None, ""
    )


def test_report_shows_the_saving_together_with_the_quality():
    results = [
        *(result("hosted", True, 1.0, 0.5) for _ in range(4)),
        *(result("auto", n > 0, 2.0, 0.25) for n in range(4)),
    ]
    text = build_report(results, {"Date": "today"})
    assert "| Hosted only | 4/4 (100%) | $2.000000 | 1.00 s |" in text
    assert "| Routed | 3/4 (75%) | $1.000000 | 2.00 s |" in text
    assert "**Quality:** -25.0 points" in text
    assert "**Cost:** -50.0%" in text
    assert "**Slow requests:** +1.00 s" in text
    assert "not a result" not in text


def test_an_unknown_cost_is_shown_and_never_compared():
    results = [
        result("hosted", True, 1.0, 0.5),
        result("hosted", True, 1.0, None),
        result("auto", True, 1.0, 0.1),
    ]
    text = build_report(results, {})
    assert "at least $0.500000 (1 unknown)" in text
    assert "**Cost:** cannot be compared" in text


def test_a_simulated_run_is_clearly_marked_and_not_compared():
    grouped = run_replay(FakeBackend("small", "5"), SimulatedBackend())
    text = build_report([r for group in grouped.values() for r in group], {})
    assert "This is a test run, not a result" in text
    assert "| Hosted only* | 0/1 (0%)* | unknown* |" in text
    assert "compared with hosted only" not in text


def test_usage_is_unknown_when_the_simulated_model_took_part():
    results = run_replay(FakeBackend("small", "no"), SimulatedBackend())
    assert results["auto"][0].completion_tokens is None
