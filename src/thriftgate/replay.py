"""Replay the fixed tasks through three setups: thriftgate replay --help

The gateway must be running, and THRIFTGATE_KEY must hold a ThriftGate key.
"""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, TypeAdapter

from thriftgate.app import build_prices
from thriftgate.checks import run_check
from thriftgate.checks.code_check import CodeRunner, DockerCodeRunner
from thriftgate.checks.types import CheckUnavailable, Task
from thriftgate.config import Settings
from thriftgate.report import SETUPS, Result, build_report
from thriftgate.resources import data_path
from thriftgate.schemas import ChatRequest

URL = "/v1/chat/completions"


class ReplayTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    prompt: str
    max_tokens: int
    check: Task  # sent to the gateway, which uses it to decide
    grade: Task  # stricter, and never sent to the gateway
    reference: str  # a correct answer, which proves that the task can be solved


class ReplayError(Exception):
    """The replay cannot give a fair result, so it stops."""


class Client(Protocol):
    """The part of httpx.Client that we use. Tests pass FastAPI's test client."""

    def post(self, url: str, *, json: Any) -> Any: ...


def load_tasks(path: Path) -> list[ReplayTask]:
    return TypeAdapter(list[ReplayTask]).validate_json(path.read_bytes())


def build_body(task: ReplayTask, setup: str, repeat: int) -> dict[str, Any]:
    # llama.cpp reuses its work when a prompt starts the same way as an earlier one. That
    # would make later setups look faster. A different first line for each run prevents it.
    marker = hashlib.sha256(f"{task.id}/{setup}/{repeat}".encode()).hexdigest()[:8]
    return {
        "model": setup,
        "messages": [{"role": "user", "content": f"[{marker}]\n{task.prompt}"}],
        "max_tokens": task.max_tokens,
        "temperature": 0,  # less randomness, so that a second run is close to the first
        "task": task.check.model_dump(exclude_none=True),
    }


def ask(client: Client, task: ReplayTask, setup: str, repeat: int, runner: CodeRunner) -> Result:
    started = time.perf_counter()
    try:
        response = client.post(URL, json=build_body(task, setup, repeat))
    except httpx.RequestError as exc:
        raise ReplayError("Cannot reach the gateway. Is it running?") from exc
    seconds = time.perf_counter() - started
    data = response.json()

    common = {
        "setup": setup,
        "task_id": task.id,
        "task_type": task.check.type,
        "repeat": repeat,
        "seconds": seconds,
    }
    if response.status_code != 200:
        error = data.get("error", {})
        message = str(error.get("message", f"HTTP {response.status_code}"))
        # A failed model call is a result. Everything else means that our setup is broken.
        if error.get("type") != "backend_error":
            raise ReplayError(message)
        return Result(
            **common,
            check_passed=False,
            correct=False,
            escalated=False,
            simulated=False,
            prompt_tokens=None,
            completion_tokens=None,
            cost_usd=None if error["maybe_billed"] else 0.0,
            models=(),
            error=message,
            answer=None,
        )

    info = data["thriftgate"]
    if info["over_budget"]:
        raise ReplayError(
            "The budget of this key is too small for the replay. Raise it with: "
            "thriftgate keys set-budget"
        )
    answer = data["choices"][0]["message"]["content"]
    grade = asyncio.run(run_check(task.grade, answer, runner))
    usages = [attempt["usage"] for attempt in info["attempts"]]
    known = None not in usages
    return Result(
        **common,
        check_passed=info["check"]["passed"],
        correct=grade.passed,
        escalated=info["escalated"],
        simulated=any(attempt["simulated"] for attempt in info["attempts"]),
        prompt_tokens=sum(u["prompt_tokens"] for u in usages) if known else None,
        completion_tokens=sum(u["completion_tokens"] for u in usages) if known else None,
        cost_usd=info["cost_usd"],
        models=tuple(attempt["upstream_model"] for attempt in info["attempts"]),
        error=None,
        answer=answer,
    )


def replay(
    client: Client,
    tasks: Sequence[ReplayTask],
    setups: Sequence[str],
    repeats: int,
    runner: CodeRunner,
    on_result: Callable[[Result], None] = lambda _: None,
    pause_seconds: float = 0,
) -> list[Result]:
    # One call that does not count, because a model's first answer is often slower.
    ask(client, tasks[0], "local", -1, runner)
    results = []
    for repeat in range(repeats):
        for index, task in enumerate(tasks):
            # Take turns at going first, so that no setup always gets a hotter computer.
            shift = (index + repeat) % len(setups)
            for setup in (*setups[shift:], *setups[:shift]):
                result = ask(client, task, setup, repeat, runner)
                results.append(result)
                on_result(result)
                time.sleep(pause_seconds)
    return results


def highest_cost(
    tasks: Sequence[ReplayTask], setups: Sequence[str], repeats: int, settings: Settings
) -> Decimal:
    """The most this replay should cost, if every routed task moves up."""
    prices = build_prices(settings)
    if settings.hosted_mode == "simulated" or prices is None:
        return Decimal(0)
    return sum(
        (
            prices.highest_cost(ChatRequest.model_validate(build_body(task, setup, 0))) * repeats
            for task in tasks
            for setup in setups
            if setup != "local"
        ),
        Decimal(0),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="thriftgate replay", description=__doc__)
    parser.add_argument("--tasks", type=Path, help="your own task file (default: 30 built in)")
    parser.add_argument("--repeats", type=int, default=3, help="times to run each task")
    parser.add_argument("--setups", nargs="+", choices=SETUPS, default=list(SETUPS))
    parser.add_argument("--only", help="run only tasks whose id starts with this, such as json")
    parser.add_argument("--out", type=Path, default=Path("reports"))
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--pause", type=float, default=0, help="seconds between requests, for provider rate limits"
    )
    parser.add_argument("--yes", action="store_true", help="do not ask before spending money")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings()
    key = os.environ.get("THRIFTGATE_KEY")
    if not key:
        print("Set THRIFTGATE_KEY first. The README shows how to create a key.")
        return 1
    tasks = [
        t
        for t in load_tasks(args.tasks or data_path("tasks/tasks.json"))
        if t.id.startswith(args.only or "")
    ]
    setups = list(dict.fromkeys(args.setups))
    if not tasks or args.repeats < 1 or args.pause < 0:
        print("Nothing to run. Check --only, --repeats and --pause.")
        return 1

    total = len(tasks) * len(setups) * args.repeats
    most = highest_cost(tasks, setups, args.repeats, settings)
    print(f"{len(tasks)} tasks x {len(setups)} setups x {args.repeats} repeats = {total} requests")
    if most and not args.yes:
        print(f"The hosted model is REAL. Highest possible cost: ${most:.4f}")
        if input("Type yes to continue: ").strip().lower() != "yes":
            print("Stopped. Nothing was sent.")
            return 1

    started = datetime.now(UTC)
    folder = args.out / started.strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    runner = DockerCodeRunner(
        image=settings.code_check_image, timeout_seconds=settings.code_check_timeout_seconds
    )
    done = 0
    try:
        with (
            httpx.Client(
                base_url=args.url,
                headers={"Authorization": f"Bearer {key}"},
                timeout=settings.request_timeout_seconds * 2 + 60,
            ) as client,
            (folder / "results.jsonl").open("w", encoding="utf-8") as file,
        ):

            def save(result: Result) -> None:
                nonlocal done
                done += 1
                file.write(json.dumps(result.to_dict(), ensure_ascii=False) + "\n")
                file.flush()
                mark = "ok   " if result.correct else ("ERROR" if result.error else "wrong")
                print(
                    f"[{done}/{total}] {result.setup:<6} {mark} "
                    f"{result.seconds:6.2f} s  {result.task_id}"
                )

            results = replay(client, tasks, setups, args.repeats, runner, save, args.pause)
    except (ReplayError, CheckUnavailable) as exc:
        print(f"\nStopped after {done} of {total} requests, so there is no report: {exc}")
        return 1
    except KeyboardInterrupt:
        print(f"\nStopped after {done} of {total} requests, so there is no report.")
        return 1

    facts = {
        "Date": started.strftime("%Y-%m-%d %H:%M UTC"),
        "Computer": f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPU cores",
        "Models": ", ".join(sorted({name for r in results for name in r.models})),
        "Tasks": f"{len(tasks)} from {args.tasks or 'the built-in set'}",
        "Repeats": f"each task run {args.repeats} time(s) per setup",
    }
    if most:
        facts["Hosted prices"] = (
            f"${settings.hosted_input_usd_per_mtok} in and "
            f"${settings.hosted_output_usd_per_mtok} out per million tokens"
        )
    report = build_report(results, facts)
    (folder / "report.md").write_text(report, encoding="utf-8")
    print(f"\n{report}\nSaved in {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
